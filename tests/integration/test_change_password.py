"""BE-29: PATCH /users/me/password — change password with session revocation."""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.core.security import decode_token
from app.models.admin_audit import AdminAuditLog
from app.models.auth_session import AuthSession
from app.models.refresh_token import RefreshToken
from app.models.user import User

PASSWORD_URL = "/api/v1/users/me/password"
PASSWORD = "Disposable-flow-test-password-123"


def session_id(account: dict) -> UUID:
    """The auth session bound to the account's access token."""
    return UUID(decode_token(account["tokens"]["access_token"], "access")["sid"])


async def user_row(system, uid: UUID) -> User:
    """Fresh ORM read of one user row."""
    async with system.db() as db:
        return await db.scalar(select(User).where(User.id == uid))


async def audit_rows(system, uid: UUID) -> list[AdminAuditLog]:
    """All password_changed audit rows targeting this user."""
    async with system.db() as db:
        return (
            (
                await db.scalars(
                    select(AdminAuditLog)
                    .where(
                        AdminAuditLog.action == "password_changed",
                        AdminAuditLog.target_user_id == uid,
                    )
                    .order_by(AdminAuditLog.created_at, AdminAuditLog.id)
                )
            )
            .all()
        )


@pytest.mark.asyncio
async def test_change_password_happy_path_keeps_calling_session(system) -> None:
    """200 + rehash + one audit row; the calling session keeps working."""
    account = await system.account()
    uid = UUID(account["id"])
    before = await user_row(system, uid)
    response = await system.http.patch(
        PASSWORD_URL,
        headers=account["headers"],
        json={"current_password": PASSWORD, "new_password": "NewSecurePass-456!"},
    )
    assert response.status_code == 200
    assert response.json()["message"] == (
        "Password changed. Other devices have been signed out."
    )
    after = await user_row(system, uid)
    assert after.hashed_password != before.hashed_password
    # Exactly one audit row with actor == target == the user.
    rows = await audit_rows(system, uid)
    assert len(rows) == 1
    assert rows[0].actor_user_id == uid
    assert rows[0].request_id  # HTTP correlation id recorded
    # The calling session survives without re-login.
    me = await system.http.get("/api/v1/users/me", headers=account["headers"])
    assert me.status_code == 200
    # The new password authenticates.
    login = await system.http.post(
        "/api/v1/auth/login", json={"email": account["email"], "password": "NewSecurePass-456!"}
    )
    assert login.status_code == 200


@pytest.mark.asyncio
async def test_change_password_revokes_other_devices_only(system) -> None:
    """A second device's session dies; the calling session and chain live."""
    account = await system.account()
    uid = UUID(account["id"])
    # Sign in again to simulate a second device.
    second = await system.http.post(
        "/api/v1/auth/login",
        json={"email": account["email"], "password": PASSWORD},
    )
    assert second.status_code == 200
    second_tokens = second.json()["data"]
    second_access = {"Authorization": "Bearer " + second_tokens["access_token"]}
    second_refresh = second_tokens["refresh_token"]
    assert second_refresh != account["tokens"]["refresh_token"]

    changed = await system.http.patch(
        PASSWORD_URL,
        headers=account["headers"],
        json={"current_password": PASSWORD, "new_password": "Rotated-Pass-789#"},
    )
    assert changed.status_code == 200
    # The other device's access token is rejected immediately.
    dead = await system.http.get("/api/v1/users/me", headers=second_access)
    assert dead.status_code == 401
    # Its refresh chain is revoked with reason "security".
    refreshed = await system.http.post(
        "/api/v1/auth/refresh", json={"refresh_token": second_refresh}
    )
    assert refreshed.status_code == 401
    assert refreshed.json()["code"] == "REFRESH_TOKEN_REVOKED"
    async with system.db() as db:
        reasons = (
            await db.scalars(
                select(AuthSession.revocation_reason).where(
                    AuthSession.user_id == uid,
                    AuthSession.revoked_at.is_not(None),
                )
            )
        ).all()
        assert set(reasons) == {"security"}
        current = await db.scalar(
            select(AuthSession).where(AuthSession.id == session_id(account))
        )
        assert current.revoked_at is None  # calling session untouched
        live_chains = (
            await db.scalars(
                select(RefreshToken).where(
                    RefreshToken.session_id == session_id(account),
                    RefreshToken.is_revoked.is_(False),
                )
            )
        ).all()
        assert live_chains  # the calling chain was never revoked


@pytest.mark.asyncio
async def test_wrong_current_password_changes_nothing(system) -> None:
    """401 INVALID_CREDENTIALS; no hash change, no revocation, no audit row."""
    account = await system.account()
    uid = UUID(account["id"])
    before = await user_row(system, uid)
    response = await system.http.patch(
        PASSWORD_URL,
        headers=account["headers"],
        json={"current_password": "WrongPassword-123!", "new_password": "Whatever-456!"},
    )
    assert response.status_code == 401
    assert response.json()["code"] == "INVALID_CREDENTIALS"
    after = await user_row(system, uid)
    assert after.hashed_password == before.hashed_password
    async with system.db() as db:
        revoked = (
            await db.scalar(
                select(func.count())
                .select_from(AuthSession)
                .where(
                    AuthSession.user_id == uid,
                    AuthSession.revoked_at.is_not(None),
                )
            )
        )
        assert revoked == 0
    assert await audit_rows(system, uid) == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        # new_password below the 8-byte floor.
        {"current_password": PASSWORD, "new_password": "Short1!"},
        # new_password beyond the 72-byte ceiling.
        {"current_password": PASSWORD, "new_password": "A1!" + "a" * 80},
        # new_password containing NUL.
        {"current_password": PASSWORD, "new_password": "Bad\x00Pass-123"},
    ],
)
async def test_new_password_validation_precedes_verification(
    system, payload: dict
) -> None:
    """422 VALIDATION_ERROR with field=new_password before any write."""
    account = await system.account()
    uid = UUID(account["id"])
    before = await user_row(system, uid)
    response = await system.http.patch(PASSWORD_URL, headers=account["headers"], json=payload)
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    after = await user_row(system, uid)
    assert after.hashed_password == before.hashed_password
    assert await audit_rows(system, uid) == []


@pytest.mark.asyncio
async def test_password_byte_boundaries_are_accepted(system) -> None:
    """Exactly 8 and exactly 72 UTF-8 bytes both change the hash."""
    account = await system.account()
    eight = "A1!aaaaa"  # exactly 8 bytes
    first = await system.http.patch(
        PASSWORD_URL,
        headers=account["headers"],
        json={"current_password": PASSWORD, "new_password": eight},
    )
    assert first.status_code == 200
    seventy_two = "A1!" + "b" * 69  # exactly 72 bytes
    second = await system.http.patch(
        PASSWORD_URL,
        headers=account["headers"],
        json={"current_password": eight, "new_password": seventy_two},
    )
    assert second.status_code == 200
    login = await system.http.post(
        "/api/v1/auth/login",
        json={"email": account["email"], "password": seventy_two},
    )
    assert login.status_code == 200


@pytest.mark.asyncio
async def test_oauth_only_account_sets_first_password_dual_auth(
    system, wire
) -> None:
    """Dual-auth (BE-29 completion, owner 2026-12-11): an OAuth-only account
    sets a FIRST-TIME password through the same endpoint - no current secret
    exists, so current_password is omitted (or ignored). Afterwards the
    account signs in with email/password too, and further changes require
    the current secret again."""
    email = f"oauth-nopw-{uuid4().hex[:8]}@example.com"
    system.emails.append(email)
    wire.google.update(email=email, sub=uuid4().hex)
    oauth_login = await system.http.post(
        "/api/v1/auth/oauth/google", json={"id_token": "synthetic-identity-token"}
    )
    assert oauth_login.status_code == 200
    headers = {
        "Authorization": "Bearer " + oauth_login.json()["data"]["access_token"]
    }

    # The profile exposes the has_password flag (never the hash itself).
    profile = await system.http.get("/api/v1/users/me", headers=headers)
    assert profile.status_code == 200
    assert profile.json()["data"]["has_password"] is False
    assert "google" in profile.json()["data"]["linked_accounts"]

    # First-time set: no current_password in the body. The caller's OWN
    # session is signed out too (owner 2026-12-11) — the fresh password must
    # be exercised through a fresh sign-in.
    first = await system.http.patch(
        PASSWORD_URL,
        headers=headers,
        json={"new_password": "FirstPass-456!"},
    )
    assert first.status_code == 200
    assert "sign in" in first.json()["message"].lower()
    revoked_after_set = await system.http.get("/api/v1/users/me", headers=headers)
    assert revoked_after_set.status_code == 401

    # A supplied current_password is meaningless against a nonexistent
    # secret - ignored rather than rejected (no oracle either way).
    email2 = f"oauth-nopw2-{uuid4().hex[:8]}@example.com"
    system.emails.append(email2)
    wire.google.update(email=email2, sub=uuid4().hex)
    oauth_login2 = await system.http.post(
        "/api/v1/auth/oauth/google", json={"id_token": "synthetic-identity-token"}
    )
    second_headers = {
        "Authorization": "Bearer " + oauth_login2.json()["data"]["access_token"]
    }
    ignored = await system.http.patch(
        PASSWORD_URL,
        headers=second_headers,
        json={"current_password": "Whatever-123!", "new_password": "FirstPass-456!"},
    )
    assert ignored.status_code == 200
    ignored_revoked = await system.http.get("/api/v1/users/me", headers=second_headers)
    assert ignored_revoked.status_code == 401

    # Email/password sign-in now works and the flag has flipped.
    login = await system.http.post(
        "/api/v1/auth/login",
        json={"email": email, "password": "FirstPass-456!"},
    )
    assert login.status_code == 200
    fresh_headers = {
        "Authorization": "Bearer " + login.json()["data"]["access_token"]
    }
    profile2 = await system.http.get("/api/v1/users/me", headers=fresh_headers)
    assert profile2.status_code == 200
    assert profile2.json()["data"]["has_password"] is True

    # From now on the account HAS a password: the change path demands the
    # current secret - missing → 422 (field-attributed), wrong → 401.
    missing = await system.http.patch(
        PASSWORD_URL,
        headers=fresh_headers,
        json={"new_password": "Rotate-789-ab!"},
    )
    assert missing.status_code == 422
    assert missing.json()["code"] == "VALIDATION_ERROR"
    assert missing.json()["field"] == "current_password"
    wrong = await system.http.patch(
        PASSWORD_URL,
        headers=fresh_headers,
        json={
            "current_password": "WrongCurrent-1!",
            "new_password": "Rotate-789-ab!",
        },
    )
    assert wrong.status_code == 401
    assert wrong.json()["code"] == "INVALID_CREDENTIALS"


@pytest.mark.asyncio
async def test_each_accepted_change_writes_exactly_one_audit_row(system) -> None:
    """Two accepted changes produce exactly two rows; failures add none."""
    account = await system.account()
    uid = UUID(account["id"])
    first = await system.http.patch(
        PASSWORD_URL,
        headers=account["headers"],
        json={"current_password": PASSWORD, "new_password": "First-Rotate-1!"},
    )
    assert first.status_code == 200
    failed = await system.http.patch(
        PASSWORD_URL,
        headers=account["headers"],
        json={"current_password": PASSWORD, "new_password": "Second-Rotate-2!"},
    )
    assert failed.status_code == 401
    second = await system.http.patch(
        PASSWORD_URL,
        headers=account["headers"],
        json={"current_password": "First-Rotate-1!", "new_password": "Second-Rotate-2!"},
    )
    assert second.status_code == 200
    rows = await audit_rows(system, uid)
    assert len(rows) == 2
