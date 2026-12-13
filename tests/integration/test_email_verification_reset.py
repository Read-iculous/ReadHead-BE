"""BE-19 email verification, password reset and anti-enumeration regressions."""

import time
from datetime import timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import func, select, update

from app.core.config import get_settings
from app.core.security import token_hash, utcnow
from app.models.auth_session import AuthSession
from app.models.email_token import EmailVerificationToken, PasswordResetToken
from app.models.user import User

PASSWORD = "Disposable-flow-test-password-123"


async def register_raw(system: SimpleNamespace, email: str, password: str = PASSWORD):
    return await system.http.post(
        "/api/v1/auth/register", json={"email": email, "password": password}
    )


async def add_token(
    system: SimpleNamespace,
    model: type[EmailVerificationToken] | type[PasswordResetToken],
    user_id: str,
    ttl_seconds: int,
) -> str:
    """Insert one token row exactly like a dispatched email would carry."""
    plaintext = uuid4().hex + uuid4().hex
    async with system.db() as db:
        async with db.begin():
            db.add(
                model(
                    user_id=user_id,
                    token_hash=token_hash(plaintext),
                    expires_at=utcnow() + timedelta(seconds=ttl_seconds),
                )
            )
    return plaintext


async def user_id_for(system: SimpleNamespace, email: str) -> str:
    async with system.db() as db:
        return str(await db.scalar(select(User.id).where(User.email == email)))


async def verified_account(system: SimpleNamespace) -> dict:
    email = f"be19-{uuid4().hex}@example.com"
    created = await register_raw(system, email)
    assert created.status_code == 201
    uid = created.json()["data"]["id"]
    from sqlalchemy import update as sa_update

    async with system.db() as db:
        async with db.begin():
            await db.execute(
                sa_update(User).where(User.id == uid).values(is_verified=True)
            )
    return dict(email=email, id=uid)


@pytest.mark.asyncio
async def test_register_dispatch_flag_and_login_gate(
    system: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Registration stays 201, stores no plaintext and blocks unverified login."""
    email = f"be19-{uuid4().hex}@example.com"
    created = await register_raw(system, email)
    assert created.status_code == 201
    body = created.json()["data"]
    assert body["is_verified"] is False
    assert body["verification_email_sent"] is False  # Resend unconfigured locally

    async with system.db() as db:
        async with db.begin():
            rows = (
                await db.scalars(
                    select(EmailVerificationToken).where(
                        EmailVerificationToken.user_id == body["id"]
                    )
                )
            ).all()
        assert len(rows) == 1
        stored = rows[0].token_hash
        assert len(stored) == 64 and all(c in "0123456789abcdef" for c in stored)

    denied = await system.http.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert denied.status_code == 403
    payload = denied.json()
    assert payload["code"] == "EMAIL_NOT_VERIFIED"
    assert payload["can_resend"] is True

    async with system.db() as db:
        count = await db.scalar(
            select(func.count())
            .select_from(AuthSession)
            .where(AuthSession.user_id == body["id"])
        )
    assert count == 0


@pytest.mark.asyncio
async def test_verify_email_success_replay_and_failures(
    system: SimpleNamespace,
) -> None:
    """Valid token verifies once; replay/unknown/used/expired behave per contract."""
    email = f"be19-{uuid4().hex}@example.com"
    created = await register_raw(system, email)
    uid = created.json()["data"]["id"]

    token = await add_token(system, EmailVerificationToken, uid, 3600)
    ok = await system.http.post("/api/v1/auth/verify-email", json={"token": token})
    assert ok.status_code == 200
    assert ok.json()["data"] == {"verified": True}
    assert "now sign in" in ok.json()["message"]

    replay = await system.http.post("/api/v1/auth/verify-email", json={"token": token})
    assert replay.status_code == 200
    assert "already verified" in replay.json()["message"]

    logged = await system.http.post(
        "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
    )
    assert logged.status_code == 200

    reuse = await system.http.post("/api/v1/auth/verify-email", json={"token": token})
    # A used token replayed after verification is neutralized by the
    # already-verified idempotency branch; a second account proves the
    # consumed-token rejection on an unverified one.
    assert reuse.status_code == 200

    other = f"be19-{uuid4().hex}@example.com"
    other_uid = (await register_raw(system, other)).json()["data"]["id"]
    used_token = await add_token(system, EmailVerificationToken, other_uid, 3600)
    async with system.db() as db:
        async with db.begin():
            await db.execute(
                update(EmailVerificationToken)
                .where(EmailVerificationToken.user_id == other_uid)
                .values(used_at=utcnow())
            )
    consumed = await system.http.post(
        "/api/v1/auth/verify-email", json={"token": used_token}
    )
    assert consumed.status_code == 400
    assert consumed.json()["code"] == "VERIFICATION_TOKEN_INVALID"

    expired_token = await add_token(system, EmailVerificationToken, other_uid, -10)
    expired = await system.http.post(
        "/api/v1/auth/verify-email", json={"token": expired_token}
    )
    assert expired.status_code == 400
    assert expired.json()["code"] == "VERIFICATION_TOKEN_EXPIRED"

    unknown = await system.http.post(
        "/api/v1/auth/verify-email", json={"token": "nonexistent-token-value"}
    )
    assert unknown.status_code == 400
    assert unknown.json()["code"] == "VERIFICATION_TOKEN_INVALID"


@pytest.mark.asyncio
async def test_resend_budget_shared_with_forgot_password(
    system: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The 4th combined email to one address within an hour returns 429."""
    cfg = get_settings()
    monkeypatch.setattr(cfg, "verification_resend_limit_per_hour", 3)
    email = f"be19-{uuid4().hex}@example.com"
    for _ in range(3):
        ok = await system.http.post(
            "/api/v1/auth/verify-email/resend", json={"email": email}
        )
        assert ok.status_code == 200
    limited = await system.http.post(
        "/api/v1/auth/verify-email/resend", json={"email": email}
    )
    assert limited.status_code == 429
    assert limited.json()["code"] == "RATE_LIMIT_EXCEEDED"
    assert limited.headers.get("retry-after")

    # The per-email budget is shared with forgot-password (§2.7.3).
    shared = await system.http.post(
        "/api/v1/auth/forgot-password", json={"email": email}
    )
    assert shared.status_code == 429

    # Unknown addresses consume the same budget.
    stranger = f"be19-{uuid4().hex}@example.com"
    for _ in range(3):
        assert (
            await system.http.post(
                "/api/v1/auth/verify-email/resend", json={"email": stranger}
            )
        ).status_code == 200
    assert (
        await system.http.post(
            "/api/v1/auth/verify-email/resend", json={"email": stranger}
        )
    ).status_code == 429


@pytest.mark.asyncio
async def test_forgot_password_neutral_and_timing(
    system: SimpleNamespace,
) -> None:
    """Registered and unknown addresses get byte-identical, stable responses."""
    account = await verified_account(system)
    known = {"email": account["email"]}
    stranger = {"email": f"be19-{uuid4().hex}@example.com"}

    async def timed(payload: dict) -> tuple[int, str, float]:
        start = time.monotonic()
        response = await system.http.post("/api/v1/auth/forgot-password", json=payload)
        return response.status_code, response.text, time.monotonic() - start

    known_code, known_text, known_time = await timed(known)
    stranger_code, stranger_text, stranger_time = await timed(stranger)
    assert known_code == stranger_code == 200
    assert known_text == stranger_text
    assert "If an account exists" in known_text
    # Timing held stable well under any observable threshold.
    assert abs(known_time - stranger_time) < 1.0

    async with system.db() as db:
        stored = (
            await db.scalars(
                select(PasswordResetToken).where(
                    PasswordResetToken.user_id == account["id"]
                )
            )
        ).all()
    assert len(stored) == 1


@pytest.mark.asyncio
async def test_reset_password_single_active_link_and_same_password_block(
    system: SimpleNamespace,
) -> None:
    """F04-C6/C8 (owner 2026-12-11): one live link at a time; a reset must
    actually change the secret, and a same-password refusal keeps the link."""
    account = await verified_account(system)
    first = await add_token(system, PasswordResetToken, account["id"], 1800)

    # C8, real issuance path: requesting a link via forgot-password voids the
    # outstanding helper-inserted one (service-level single-active policy).
    await system.http.post(
        "/api/v1/auth/forgot-password", json={"email": account["email"]}
    )
    async with system.db() as db:
        row = await db.scalar(
            select(PasswordResetToken).where(
                PasswordResetToken.token_hash == token_hash(first)
            )
        )
        assert row is not None and row.used_at is not None

    second = await add_token(system, PasswordResetToken, account["id"], 1800)
    # C8: the voided link is refused at the reset endpoint too.
    voided = await system.http.post(
        "/api/v1/auth/reset-password",
        json={"token": first, "new_password": "AnyFreshPassword123!"},
    )
    assert voided.status_code == 400
    assert voided.json()["code"] == "RESET_TOKEN_INVALID"

    # C6: the current password is refused without consuming the live link.
    same = await system.http.post(
        "/api/v1/auth/reset-password",
        json={"token": second, "new_password": PASSWORD},
    )
    assert same.status_code == 400
    assert same.json()["code"] == "SAME_PASSWORD"

    # The refusal left the link live — a real change still goes through.
    changed = await system.http.post(
        "/api/v1/auth/reset-password",
        json={"token": second, "new_password": "NewSecurePassword123!"},
    )
    assert changed.status_code == 200
    login = await system.http.post(
        "/api/v1/auth/login",
        json={"email": account["email"], "password": "NewSecurePassword123!"},
    )
    assert login.status_code == 200

    # C8: a success also voids any link issued before it — replay is dead.
    third = await add_token(system, PasswordResetToken, account["id"], 1800)
    await system.http.post(
        "/api/v1/auth/reset-password",
        json={"token": third, "new_password": "EvenNewerPassword123!"},
    )
    replay_third = await system.http.post(
        "/api/v1/auth/reset-password",
        json={"token": third, "new_password": "ReplayPassword123!"},
    )
    assert replay_third.status_code == 400
    assert replay_third.json()["code"] == "RESET_TOKEN_INVALID"


@pytest.mark.asyncio
async def test_reset_password_revokes_every_session(
    system: SimpleNamespace,
) -> None:
    """Success invalidates old tokens on all devices and cannot be replayed."""
    account = await verified_account(system)
    old_login = await system.http.post(
        "/api/v1/auth/login", json={"email": account["email"], "password": PASSWORD}
    )
    assert old_login.status_code == 200
    old_tokens = old_login.json()["data"]

    token = await add_token(system, PasswordResetToken, account["id"], 1800)
    reset = await system.http.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "new_password": "NewSecurePassword123!"},
    )
    assert reset.status_code == 200

    # Old access token fails the authoritative session check.
    stale = await system.http.get(
        "/api/v1/users/me",
        headers={"Authorization": "Bearer " + old_tokens["access_token"]},
    )
    assert stale.status_code == 401

    replay = await system.http.post(
        "/api/v1/auth/reset-password",
        json={"token": token, "new_password": "AnotherPassword123!"},
    )
    assert replay.status_code == 400
    assert replay.json()["code"] == "RESET_TOKEN_INVALID"

    policy = await system.http.post(
        "/api/v1/auth/reset-password",
        json={"token": uuid4().hex, "new_password": "short"},
    )
    assert policy.status_code == 422

    new_login = await system.http.post(
        "/api/v1/auth/login",
        json={"email": account["email"], "password": "NewSecurePassword123!"},
    )
    assert new_login.status_code == 200


@pytest.mark.asyncio
async def test_change_email_requires_password_and_reverification(
    system: SimpleNamespace,
) -> None:
    """PATCH /users/me enforces current_password, uniqueness and re-verification."""
    account = await system.account()
    new_email = f"be19-renamed-{uuid4().hex}@example.com"

    missing = await system.http.patch(
        "/api/v1/users/me",
        headers=account["headers"],
        json={"email": new_email},
    )
    assert missing.status_code == 401
    assert missing.json()["code"] == "INVALID_CREDENTIALS"

    wrong = await system.http.patch(
        "/api/v1/users/me",
        headers=account["headers"],
        json={"email": new_email, "current_password": "wrong-password"},
    )
    assert wrong.status_code == 401

    plain = await system.http.patch(
        "/api/v1/users/me",
        headers=account["headers"],
        json={"full_name": "Renamed User"},
    )
    assert plain.status_code == 200
    assert plain.json()["data"]["full_name"] == "Renamed User"
    assert plain.json()["data"]["email"] == account["email"]

    changed = await system.http.patch(
        "/api/v1/users/me",
        headers=account["headers"],
        json={"email": new_email, "current_password": account["password"]},
    )
    assert changed.status_code == 200
    data = changed.json()["data"]
    assert data["email"] == new_email
    assert data["is_verified"] is False
    assert data["verification_email_sent"] is False

    # Uniqueness: taking another account's address is rejected.
    second = await system.account()
    duplicate = await system.http.patch(
        "/api/v1/users/me",
        headers=account["headers"],
        json={"email": second["email"], "current_password": account["password"]},
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "EMAIL_ALREADY_EXISTS"

    # Grace (§3.5): the OLD email remains the login identity while the change
    # is pending; the NEW address is not an identity at all yet (uniform 401).
    gated = await system.http.post(
        "/api/v1/auth/login", json={"email": new_email, "password": account["password"]}
    )
    assert gated.status_code == 401
    assert gated.json()["code"] == "INVALID_CREDENTIALS"
    grace = await system.http.post(
        "/api/v1/auth/login",
        json={"email": account["email"], "password": account["password"]},
    )
    assert grace.status_code == 200


@pytest.mark.asyncio
async def test_admin_send_reset_link_contract(
    system: SimpleNamespace,
) -> None:
    """Admin-only, 404 for unknown IDs, neutral for OAuth-only targets."""
    admin, account = await system.account(admin=True), await system.account()

    forbidden = await system.http.post(
        f"/api/v1/admin/users/{account['id']}/send-reset-link",
        headers=account["headers"],
    )
    assert forbidden.status_code == 403
    assert forbidden.json()["code"] == "FORBIDDEN_RESOURCE"

    missing = await system.http.post(
        f"/api/v1/admin/users/{uuid4()}/send-reset-link",
        headers=admin["headers"],
    )
    assert missing.status_code == 404
    assert missing.json()["code"] == "USER_NOT_FOUND"

    ok = await system.http.post(
        f"/api/v1/admin/users/{account['id']}/send-reset-link",
        headers=admin["headers"],
    )
    assert ok.status_code == 200
    assert ok.text == (
        '{"data":null,'
        '"message":"If that account exists, a reset link has been sent."}'
    )
    async with system.db() as db:
        count = await db.scalar(
            select(func.count())
            .select_from(PasswordResetToken)
            .where(PasswordResetToken.user_id == account["id"])
        )
    assert count == 1

    # OAuth-only target: neutral 200 and no reset token issued.
    oauth_only = await system.account()
    async with system.db() as db:
        async with db.begin():
            await db.execute(
                update(User)
                .where(User.id == oauth_only["id"])
                .values(hashed_password=None)
            )
    neutral = await system.http.post(
        f"/api/v1/admin/users/{oauth_only['id']}/send-reset-link",
        headers=admin["headers"],
    )
    assert neutral.status_code == 200
    async with system.db() as db:
        none_count = await db.scalar(
            select(func.count())
            .select_from(PasswordResetToken)
            .where(PasswordResetToken.user_id == oauth_only["id"])
        )
    assert none_count == 0
