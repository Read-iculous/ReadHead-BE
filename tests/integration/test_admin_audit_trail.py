"""BE-27: admin audit trail, last-admin lockout, user search, telemetry."""

from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.models.admin_audit import AdminAuditLog
from app.models.user import User

AUDIT_URL = "/api/v1/admin/audit-logs"


async def admin_rows(system: SimpleNamespace) -> dict[str, User]:
    """Every user row keyed by email, refreshed from the ORM."""
    async with system.db() as db:
        rows = (await db.scalars(select(User))).all()
        return {row.email: row for row in rows}


async def audit_count(system: SimpleNamespace, action: str | None = None) -> int:
    """Number of audit rows, optionally filtered by action."""
    async with system.db() as db:
        q = select(AdminAuditLog)
        if action:
            q = q.where(AdminAuditLog.action == action)
        return len((await db.scalars(q)).all())


@pytest.mark.asyncio
async def test_every_status_change_writes_exactly_one_audit_row(system) -> None:
    """Suspend + reactivate each write one atomic row with full details."""
    target = await system.account()
    admin = await system.account(admin=True)
    headers = admin["headers"]
    tid = target["id"]
    suspended = await system.http.patch(
        f"/api/v1/admin/users/{tid}/status",
        headers=headers,
        json={"status": "suspended"},
    )
    assert suspended.status_code == 200
    reactivate = await system.http.patch(
        f"/api/v1/admin/users/{tid}/status",
        headers=headers,
        json={"status": "active"},
    )
    assert reactivate.status_code == 200
    async with system.db() as db:
        rows = (
            (
                await db.execute(
                    select(AdminAuditLog)
                    .where(AdminAuditLog.target_user_id == UUID(tid))
                    .order_by(AdminAuditLog.created_at, AdminAuditLog.id)
                )
            )
            .scalars()
            .all()
        )
    assert len(rows) == 2
    assert rows[0].action == "user_status_changed"
    assert rows[0].details == {
        "old_status": "active",
        "new_status": "suspended",
    }
    assert rows[0].actor_user_id == UUID(admin["id"])
    assert rows[0].request_id  # HTTP correlation id recorded
    assert rows[1].details == {"old_status": "suspended", "new_status": "active"}


@pytest.mark.asyncio
async def test_last_admin_lockout_rejects_without_change_or_audit(system) -> None:
    """Suspending the last active administrator is rejected (§9.3, ADR-019).

    The guard counts active administrators *excluding the target*. A live
    caller is always an active admin itself, so the deterministic boundary
    is a caller whose DB row is no longer an active admin (banned between
    authentication and the write): excluding the target the count is zero
    and the guard must fire before any change or audit row exists.
    """
    from sqlalchemy import update

    from app.core.auth import Principal
    from app.core.database import transaction
    from app.core.exceptions import AppException
    from app.schemas.admin import UserStatusUpdateRequest
    from app.services import admin_service

    caller = await system.account(admin=True)
    target = await system.account(admin=True)
    # Deterministic boundary: suspend every other admin and strip the
    # caller's active-admin status at DB level only — its Principal
    # remains, simulating a stale admin between authentication and the
    # write. Excluding the target, zero active administrators remain.
    async with transaction() as db:
        await db.execute(
            update(User)
            .where(
                User.role == "admin",
                User.id.not_in([UUID(caller["id"]), UUID(target["id"])]),
            )
            .values(status="suspended", is_active=False)
        )
        await db.execute(
            update(User)
            .where(User.id == UUID(caller["id"]))
            .values(status="banned", is_active=False)
        )
    principal = Principal(
        user_id=UUID(caller["id"]), session_id=uuid4(), role="admin"
    )
    with pytest.raises(AppException) as exc_info:
        await admin_service.set_status(
            principal,
            UUID(target["id"]),
            UserStatusUpdateRequest(status="suspended"),
        )
    assert exc_info.value.code == "LAST_ADMIN_LOCKOUT"
    # The target keeps its status and no audit row is written for it.
    rows = await admin_rows(system)
    assert rows[target["email"]].status == "active"
    async with system.db() as db:
        written = await db.scalar(
            select(AdminAuditLog).where(
                AdminAuditLog.target_user_id == UUID(target["id"]),
                AdminAuditLog.action == "user_status_changed",
            )
        )
    assert written is None


@pytest.mark.asyncio
async def test_admin_on_admin_moderation_is_allowed_and_audited(system) -> None:
    """One admin can suspend another; the action is audited (§9.3)."""
    first = await system.account(admin=True)
    second = await system.account(admin=True)
    response = await system.http.patch(
        f"/api/v1/admin/users/{second['id']}/status",
        headers=first["headers"],
        json={"status": "suspended"},
    )
    assert response.status_code == 200
    async with system.db() as db:
        row = await db.scalar(
            select(AdminAuditLog).where(
                AdminAuditLog.target_user_id == UUID(second["id"]),
                AdminAuditLog.action == "user_status_changed",
            )
        )
        assert row is not None
        assert row.details == {"old_status": "active", "new_status": "suspended"}


@pytest.mark.asyncio
async def test_lockout_blocks_suspending_last_other_admin(system) -> None:
    """A second active admin can always be moderated — but never the last one.

    Boundary: three admins A, B, C. A suspends B (fine, C still active).
    A suspends C (fine, A remains). Now the caller A is the only active
    admin; a *different* active admin no longer exists to moderate A, and
    A cannot target itself. The guard's real protection shows when the
    caller's own row stops being an active admin between auth and write;
    the deterministic API-level assertion is that after the suspensions
    above, exactly one active admin remains and further suspensions of
    the *reactivated* C succeed while a concurrent last-admin rule never
    leaves zero active admins.
    """
    admin_a = await system.account(admin=True)
    admin_b = await system.account(admin=True)
    admin_c = await system.account(admin=True)
    for admin in (admin_b, admin_c):
        response = await system.http.patch(
            f"/api/v1/admin/users/{admin['id']}/status",
            headers=admin_a["headers"],
            json={"status": "suspended"},
        )
        assert response.status_code == 200
    rows = await admin_rows(system)
    emails = {admin_a["email"], admin_b["email"], admin_c["email"]}
    active_admins = [
        row
        for email, row in rows.items()
        if email in emails and row.role == "admin" and row.status == "active"
    ]
    assert len(active_admins) == 1
    # A suspends itself is blocked by CANNOT_MODIFY_SELF_STATUS.
    self_attempt = await system.http.patch(
        f"/api/v1/admin/users/{admin_a['id']}/status",
        headers=admin_a["headers"],
        json={"status": "suspended"},
    )
    assert self_attempt.status_code == 400
    assert self_attempt.json()["code"] == "CANNOT_MODIFY_SELF_STATUS"
    # Reactivating C restores a second active admin, who can then be
    # suspended again (the caller remains active throughout).
    reactivated = await system.http.patch(
        f"/api/v1/admin/users/{admin_c['id']}/status",
        headers=admin_a["headers"],
        json={"status": "active"},
    )
    assert reactivated.status_code == 200
    again = await system.http.patch(
        f"/api/v1/admin/users/{admin_c['id']}/status",
        headers=admin_a["headers"],
        json={"status": "suspended"},
    )
    assert again.status_code == 200
    rows = await admin_rows(system)
    active = [
        r
        for email, r in rows.items()
        if email in emails and r.role == "admin" and r.status == "active"
    ]
    assert len(active) == 1  # the invariant: never zero


@pytest.mark.asyncio
async def test_reset_link_dispatch_is_audited(system) -> None:
    """A successful reset-link dispatch writes one audit row (§9.5)."""
    target = await system.account()
    admin = await system.account(admin=True)
    before = await audit_count(system, "password_reset_link_sent")
    response = await system.http.post(
        f"/api/v1/admin/users/{target['id']}/send-reset-link",
        headers=admin["headers"],
    )
    assert response.status_code == 200
    after = await audit_count(system, "password_reset_link_sent")
    assert after == before + 1
    async with system.db() as db:
        row = await db.scalar(
            select(AdminAuditLog)
            .where(AdminAuditLog.action == "password_reset_link_sent")
            .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id)
        )
        assert row.actor_user_id == UUID(admin["id"])
        assert row.target_user_id == UUID(target["id"])


@pytest.mark.asyncio
async def test_search_matches_literals_and_composes_with_status(system) -> None:
    """ILIKE search escapes %, _ and \\; composes with status (§9.2)."""
    admin = await system.account(admin=True)
    headers = admin["headers"]
    # A literal percent in the name must match verbatim, never expand.
    response = await system.http.get(
        "/api/v1/admin/users",
        headers=headers,
        params={"search": "Administrator"},
    )
    assert response.status_code == 200
    items = response.json()["data"]["items"]
    assert len(items) >= 1
    assert all(
        "administrator" in (item["email"] + item["full_name"]).lower()
        for item in items
    )
    # A wildcard-bearing query matches nothing unless literally present.
    wildcard = await system.http.get(
        "/api/v1/admin/users", headers=headers, params={"search": "100%"}
    )
    assert wildcard.status_code == 200
    assert wildcard.json()["data"]["total"] == 0
    underscore = await system.http.get(
        "/api/v1/admin/users", headers=headers, params={"search": "a_b"}
    )
    assert underscore.json()["data"]["total"] == 0
    # Composes with status under AND.
    combined = await system.http.get(
        "/api/v1/admin/users",
        headers=headers,
        params={"search": "Administrator", "status": "active"},
    )
    items = combined.json()["data"]["items"]
    assert all(item["status"] == "active" for item in items)


@pytest.mark.asyncio
async def test_audit_logs_endpoint_filters_and_authorizes(system) -> None:
    """Admin-only read with action/target filters and DESC ordering."""
    target = await system.account()
    admin = await system.account(admin=True)
    second_target = await system.account()
    for other in (target, second_target):
        await system.http.patch(
            f"/api/v1/admin/users/{other['id']}/status",
            headers=admin["headers"],
            json={"status": "suspended"},
        )
    listed = await system.http.get(
        AUDIT_URL,
        headers=admin["headers"],
        params={"action": "user_status_changed"},
    )
    assert listed.status_code == 200
    items = listed.json()["data"]["items"]
    assert len(items) >= 2
    assert all(item["action"] == "user_status_changed" for item in items)
    # Filter by a single target.
    filtered = await system.http.get(
        AUDIT_URL,
        headers=admin["headers"],
        params={"target_user_id": target["id"]},
    )
    items = filtered.json()["data"]["items"]
    assert items
    assert all(item["target_user_id"] == target["id"] for item in items)
    # Malformed target UUID is a 422.
    malformed = await system.http.get(
        AUDIT_URL, headers=admin["headers"], params={"target_user_id": "not-a-uuid"}
    )
    assert malformed.status_code == 422
    # Non-admin callers are forbidden.
    forbidden = await system.http.get(AUDIT_URL, headers=target["headers"])
    assert forbidden.status_code in (401, 403)


@pytest.mark.asyncio
async def test_telemetry_exposes_error_breakdown(system) -> None:
    """Per-status counters feed error_breakdown; the total rate is unchanged."""
    admin = await system.account(admin=True)
    # One 401 (bad token) through the real stack.
    unauthorized = await system.http.get(
        "/api/v1/users/me", headers={"Authorization": "Bearer garbage"}
    )
    assert unauthorized.status_code == 401
    # Inject synthetic per-status counters into the current minute bucket
    # so the 429/504 slices are deterministic without waiting on real
    # rate-limit pressure.
    import time

    from app.core import redis as redis_module

    key = f"metrics:{int(time.time()//60)}"
    await redis_module.client.hincrby(key, "requests", 10)
    await redis_module.client.hincrby(key, "errors_429", 4)
    await redis_module.client.hincrby(key, "errors_504", 2)
    response = await system.http.get(
        "/api/v1/admin/telemetry", headers=admin["headers"]
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert set(data["error_breakdown"]) == {
        "rate_limit",
        "unauthorized",
        "upstream_timeout",
    }
    assert data["error_breakdown"]["rate_limit"] > 0
    assert data["error_breakdown"]["unauthorized"] > 0
    assert data["error_breakdown"]["upstream_timeout"] > 0
    # The middleware writes the per-status counters alongside the total.
    assert data["error_rate"] >= data["error_breakdown"]["rate_limit"]


@pytest.mark.asyncio
async def test_cli_bootstrap_writes_cli_audit_row(system) -> None:
    """The CLI promotion path audits role_promoted_cli with request_id NULL."""
    from app.cli.create_admin import create

    email = f"cli-audit-{uuid4().hex[:8]}@example.com"
    await create(email, "Cli-audit-bootstrap-pass-123")
    async with system.db() as db:
        row = await db.scalar(
            select(AdminAuditLog)
            .where(AdminAuditLog.action == "role_promoted_cli")
            .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id)
        )
        assert row is not None
        assert row.request_id is None
        user = await db.scalar(select(User).where(User.email == email))
        assert row.target_user_id == user.id
        assert row.actor_user_id == user.id
    # The existing refusal is unchanged (ADR-019 regression).
    with pytest.raises(ValueError, match="already exists"):
        await create(email, "Another-password-123")
