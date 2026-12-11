"""Account creation, provider login and session-scoped token lifecycle."""

import asyncio
import secrets
from datetime import timedelta
from uuid import UUID, uuid4

import httpx
from pydantic import TypeAdapter
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import redis
from app.core.auth import Principal
from app.core.config import get_settings
from app.core.database import transaction
from app.core.exceptions import AppException
from app.core.limiter import (
    clear_login_failures,
    enforce_email_budget,
    enforce_login_lockout,
    record_login_failure,
)
from app.core.security import (
    decode_token,
    hash_password,
    make_pair,
    token_hash,
    utcnow,
    verify_password,
)
from app.models.auth_session import AuthSession
from app.models.email_token import EmailVerificationToken, PasswordResetToken
from app.models.refresh_token import RefreshToken
from app.models.user import OAuthAccount, User
from app.models.user_setting import UserSetting
from app.schemas.auth import (
    ForgotPasswordRequest,
    ResetPasswordRequest,
    UserLoginRequest,
    UserRegisterRequest,
    VerifyEmailRequest,
    VerifyEmailResendRequest,
)
from app.schemas.common import public
from app.schemas.oauth import GitHubEmail, GitHubIdentity, GitHubToken, GoogleIdentity
from app.services import email_service
from app.services.common import USER_FIELDS, lock_user, sync_stamp

DUMMY_HASH = hash_password("unavailable-account-password")


async def _create_verification_token(
    db: AsyncSession, user_id: UUID, pending_email: str | None = None
) -> str:
    """Persist one hashed verification token; return the plaintext link value.

    `pending_email` is NULL for registration verification and set for the
    pending address of an email change (§3.5) so superseded links (§2.11) can
    be told apart from the live one.
    """
    cfg = get_settings()
    plaintext = secrets.token_urlsafe(32)
    db.add(
        EmailVerificationToken(
            user_id=user_id,
            token_hash=token_hash(plaintext),
            pending_email=pending_email,
            expires_at=utcnow() + timedelta(hours=cfg.verification_token_ttl_hours),
        )
    )
    return plaintext


async def _create_reset_token(db: AsyncSession, user_id: UUID) -> str:
    """Persist one hashed reset token; return the plaintext link value.

    Single-active-link policy (F04-C8 owner decision): issuing a new link
    voids every outstanding one, so an old link never survives a new request.
    """
    await db.execute(
        update(PasswordResetToken)
        .where(
            PasswordResetToken.user_id == user_id,
            PasswordResetToken.used_at.is_(None),
        )
        .values(used_at=utcnow())
    )
    cfg = get_settings()
    plaintext = secrets.token_urlsafe(32)
    db.add(
        PasswordResetToken(
            user_id=user_id,
            token_hash=token_hash(plaintext),
            expires_at=utcnow()
            + timedelta(minutes=cfg.password_reset_token_ttl_minutes),
        )
    )
    return plaintext


async def register(data: UserRegisterRequest) -> dict:
    """Create a unique account, its default settings and a verification email."""
    hashed = await asyncio.to_thread(hash_password, data.password.get_secret_value())
    token = None
    try:
        async with transaction() as db:
            user = User(
                email=data.email, hashed_password=hashed, full_name=data.full_name
            )
            db.add(user)
            await db.flush()
            stamp = await sync_stamp(db, user.id)
            db.add(UserSetting(user_id=user.id, updated_at=stamp))
            await db.flush()
            token = await _create_verification_token(db, user.id)
            body = public(user, USER_FIELDS)
            # Provisional dispatch outcome; mail errors can only downgrade this
            # to a sanitized log, never a failed registration.
            body["verification_email_sent"] = email_service.configured()
    except IntegrityError:
        # Anti-enumeration (§2.1, validation C16): an already-registered
        # address is INDISTINGUISHABLE from a fresh one at the API level —
        # the same 201-shaped body with a synthetic id and NO email
        # dispatched. A legitimate owner still gets a real message by
        # requesting a resend from /verify-email, which targets the address.
        return {
            "data": {
                "id": str(uuid4()),
                "email": data.email,
                "full_name": data.full_name,
                "avatar_url": None,
                "role": "user",
                "status": "active",
                "is_verified": False,
                "created_at": utcnow().isoformat(),
                "verification_email_sent": True,
            }
        }
    if token:
        # Fire-and-forget after the user commit; never blocks the 201.
        email_service.dispatch("verification", data.email, token)
    return {"data": body}


async def issue_session(db: AsyncSession, user: User, device: str | None) -> dict:
    """Persist one login session and the hash of its first refresh JWT."""
    # Bcrypt/provider verification can overlap a ban/delete; discard the old snapshot.
    user = await lock_user(db, user.id)
    if user.status != "active" or not user.is_active:
        raise AppException(401, "USER_SUSPENDED", "Account is not active")
    sid, rid = uuid4(), uuid4()
    pair, expiry = make_pair(user.id, sid, rid)
    db.add(
        AuthSession(
            id=sid, user_id=user.id, expires_at=expiry, device_info=(device or "")[:255]
        )
    )
    await db.flush()
    db.add(
        RefreshToken(
            id=rid,
            user_id=user.id,
            session_id=sid,
            token_hash=token_hash(pair["refresh_token"]),
            expires_at=expiry,
            device_info=(device or "")[:255],
        )
    )
    return {"data": pair}


async def login(data: UserLoginRequest, device: str | None) -> dict:
    """Verify credentials without revealing whether an email exists."""
    await enforce_login_lockout(data.email)
    async with transaction() as db:
        user = await db.scalar(
            select(User).where(User.email == data.email.strip().casefold())
        )
        hashed = user.hashed_password if user and user.hashed_password else DUMMY_HASH
        valid = await asyncio.to_thread(
            verify_password, data.password.get_secret_value(), hashed
        )
        if not user or not user.hashed_password or not valid:
            await record_login_failure(data.email)
            raise AppException(
                401, "INVALID_CREDENTIALS", "Incorrect email or password"
            )
        if not user.is_verified and user.pending_email is None:
            # Mandatory verification gate (§2.7): no auth_sessions row is
            # created. A user with an in-flight email change (§3.5) is exempt:
            # only previously verified accounts can reach that state, and the
            # OLD email remains the login identity during the grace period.
            raise AppException(
                403,
                "EMAIL_NOT_VERIFIED",
                "Verify your email address before signing in",
                can_resend=True,
            )
        pair = await issue_session(db, user, device)
    await clear_login_failures(data.email)
    return pair


async def email_for_principal(principal: Principal) -> str | None:
    """Resolve the authenticated caller's current address for resend (§2.7.1).

    While an email change is in flight (§3.5) verification is pending for the
    NEW address, so resends target it.
    """
    async with transaction() as db:
        user = await db.get(User, principal.user_id)
        if user is None:
            return None
        return user.pending_email or user.email


async def verify_email(data: VerifyEmailRequest) -> dict:
    """Consume a verification token with idempotent already-verified semantics."""
    digest = token_hash(data.token.get_secret_value())
    async with transaction() as db:
        row = await db.scalar(
            select(EmailVerificationToken)
            .where(EmailVerificationToken.token_hash == digest)
            .with_for_update()
        )
        if row and secrets.compare_digest(row.token_hash, digest):
            user = await db.get(User, row.user_id)
            if user and user.is_verified:
                # Replayed link on a verified account stays a neutral success.
                return {
                    "data": {"verified": True},
                    "message": "Email already verified.",
                }
            if row.used_at:
                raise AppException(
                    400,
                    "VERIFICATION_TOKEN_INVALID",
                    "Verification token is not recognized",
                )
            if row.expires_at <= utcnow():
                raise AppException(
                    400,
                    "VERIFICATION_TOKEN_EXPIRED",
                    "Verification token has expired",
                )
            if user is None:
                raise AppException(
                    400,
                    "VERIFICATION_TOKEN_INVALID",
                    "Verification token is not recognized",
                )
            # Pending-state check (§2.11): a change-verification link only
            # matches while its address is STILL the user's pending one; a
            # superseded link becomes a neutral invalid token.
            if row.pending_email != user.pending_email:
                raise AppException(
                    400,
                    "VERIFICATION_TOKEN_INVALID",
                    "Verification token is not recognized",
                )
            row.used_at = utcnow()
            if user.pending_email:
                # §3.5: verification of the NEW address completes the change —
                # the pending address replaces the login identity.
                taken = await db.scalar(
                    select(User.id).where(
                        User.email == user.pending_email, User.id != user.id
                    )
                )
                if taken:
                    raise AppException(
                        409,
                        "EMAIL_ALREADY_EXISTS",
                        "Email is already registered",
                        "email",
                    )
                user.email = user.pending_email
                user.pending_email = None
            user.is_verified = True
            return {
                "data": {"verified": True},
                "message": "Email verified. You can now sign in.",
            }
        raise AppException(
            400,
            "VERIFICATION_TOKEN_INVALID",
            "Verification token is not recognized",
        )


async def resend_verification(data: VerifyEmailResendRequest) -> dict:
    """Re-send the verification email under a per-address hourly budget."""
    cfg = get_settings()
    if data.email is None:
        # Unauthenticated callers must supply the address; nothing is revealed.
        return {
            "data": None,
            "message": "If that address can be verified, a new email has been sent.",
        }
    await enforce_email_budget(data.email, cfg.verification_resend_limit_per_hour)
    token = None
    target = data.email.strip().casefold()
    async with transaction() as db:
        user = await db.scalar(
            select(User).where(
                (User.email == target) | (User.pending_email == target)
            )
        )
        if user and not user.is_verified:
            token = await _create_verification_token(
                db, user.id, pending_email=user.pending_email
            )
            # §2.9: the resend goes to whichever address is current — the
            # pending one while a change is in flight.
            target = user.pending_email or user.email
    if token:
        email_service.dispatch("verification", target, token)
    return {
        "data": None,
        "message": "If that address can be verified, a new email has been sent.",
    }


async def forgot_password(data: ForgotPasswordRequest) -> dict:
    """Always answer neutrally under a per-address budget (anti-enumeration)."""
    cfg = get_settings()
    await enforce_email_budget(data.email, cfg.verification_resend_limit_per_hour)
    # Constant work discriminator: unknown addresses burn the same bcrypt cost.
    await asyncio.to_thread(verify_password, "timing-equalizer", DUMMY_HASH)
    token = None
    kind = ""
    async with transaction() as db:
        user = await db.scalar(
            select(User).where(User.email == data.email.strip().casefold())
        )
        if user:
            if user.hashed_password:
                token = await _create_reset_token(db, user.id)
                kind = "reset"
            else:
                # OAuth-only account: no reset token against a missing credential.
                kind = "oauth_no_password"
    if token:
        email_service.dispatch("reset", data.email, token)
    elif kind:
        email_service.dispatch(kind, data.email)
    return {
        "data": None,
        "message": "If an account exists for that address, a reset link has been sent.",
    }


async def reset_password(data: ResetPasswordRequest) -> dict:
    """Consume the reset token, set the new hash and revoke every session."""
    digest = token_hash(data.token.get_secret_value())
    async with transaction() as db:
        row = await db.scalar(
            select(PasswordResetToken)
            .where(PasswordResetToken.token_hash == digest)
            .with_for_update()
        )
        if row and secrets.compare_digest(row.token_hash, digest):
            if row.used_at:
                raise AppException(
                    400, "RESET_TOKEN_INVALID", "Reset token is not recognized"
                )
            if row.expires_at <= utcnow():
                raise AppException(
                    400, "RESET_TOKEN_EXPIRED", "Reset token has expired"
                )
            user = await lock_user(db, row.user_id)
            new_plain = data.new_password.get_secret_value()
            if user.hashed_password and await asyncio.to_thread(
                verify_password, new_plain, user.hashed_password
            ):
                # F04-C6 (owner): a reset must actually change the secret;
                # reusing the current password is refused WITHOUT consuming
                # the link, so the user can retry with a different one.
                raise AppException(
                    400, "SAME_PASSWORD", "Choose a password you did not use before"
                )
            row.used_at = utcnow()
            user.hashed_password = await asyncio.to_thread(hash_password, new_plain)
            sids = await revoke_sessions(db, user.id, "security")
            # F04-C8: a completed reset voids every OTHER outstanding link —
            # a leaked older link must not outlive the password change.
            await db.execute(
                update(PasswordResetToken)
                .where(
                    PasswordResetToken.user_id == user.id,
                    PasswordResetToken.used_at.is_(None),
                )
                .values(used_at=utcnow())
            )
        else:
            raise AppException(
                400, "RESET_TOKEN_INVALID", "Reset token is not recognized"
            )
    for sid in sids:
        # In-flight streams terminate; all devices must sign in again (§2.5/§2.8).
        await redis.mark_session_revoked(str(sid))
        await redis.purge_grace(str(sid))
    return {
        "data": None,
        "message": "Password updated. Please sign in again on all devices.",
    }


async def change_password(
    principal: Principal, data, request_id: str | None
) -> dict:
    """Verify the current secret, rehash and revoke every other session (§3.9).

    Dual-auth (BE-29): an OAuth-only account (no password) uses this same
    endpoint to SET a first-time password - no current secret exists to
    verify, so `current_password` may be omitted and is ignored if present.
    """
    new_plain = data.new_password.get_secret_value()
    sids: list[UUID] = []
    async with transaction() as db:
        user = await lock_user(db, principal.user_id)
        first_time = user.hashed_password is None
        if not first_time:
            if data.current_password is None:
                raise AppException(
                    422,
                    "VALIDATION_ERROR",
                    "Current password is required to change an existing password",
                    "current_password",
                )
            if not await asyncio.to_thread(
                verify_password,
                data.current_password.get_secret_value(),
                user.hashed_password,
            ):
                raise AppException(
                    401, "INVALID_CREDENTIALS", "Current password is incorrect"
                )
        user.hashed_password = await asyncio.to_thread(hash_password, new_plain)
        # Revoke every session EXCEPT the calling one on a normal change; a
        # FIRST-TIME set (dual-auth) signs the caller out as well (owner
        # decision 2026-12-11): the fresh password must be exercised through a
        # fresh sign-in, and the client profile is stale the moment the flag
        # flips.
        query = select(AuthSession).where(AuthSession.user_id == principal.user_id)
        if not first_time:
            query = query.where(AuthSession.id != principal.session_id)
        rows = (
            await db.scalars(query.order_by(AuthSession.id).with_for_update())
        ).all()
        for row in rows:
            if not row.revoked_at:
                row.revoked_at, row.revocation_reason = utcnow(), "security"
        sids = [row.id for row in rows if row.revocation_reason == "security"]
        if sids:
            await db.execute(
                update(RefreshToken)
                .where(
                    RefreshToken.session_id.in_(sids),
                    RefreshToken.is_revoked.is_(False),
                )
                .values(is_revoked=True, revoked_at=utcnow(), revocation_reason="security")
            )
        from app.models.admin_audit import AdminAuditLog

        db.add(
            AdminAuditLog(
                actor_user_id=principal.user_id,
                target_user_id=principal.user_id,
                action="password_changed",
                details={"session_kept": None if first_time else str(principal.session_id)},
                request_id=request_id,
            )
        )
    for sid in sids:
        await redis.mark_session_revoked(str(sid))
        await redis.purge_grace(str(sid))
    if first_time:
        return {
            "data": None,
            "message": "Password set. Please sign in with your new password.",
        }
    return {
        "data": None,
        "message": "Password changed. Other devices have been signed out.",
    }


async def checked_session(
    db: AsyncSession, user_id: UUID, sid: UUID, lock: bool = True
) -> tuple[AuthSession, User]:
    """Revalidate authoritative session and account state after acquiring locks."""
    user = (
        await lock_user(db, user_id)
        if lock
        else await db.get(User, user_id, populate_existing=True)
    )
    q = select(AuthSession).where(AuthSession.id == sid, AuthSession.user_id == user_id)
    if lock:
        q = q.with_for_update()
    session = await db.scalar(q.execution_options(populate_existing=True))
    if not user or not session:
        raise AppException(401, "UNAUTHORIZED", "Session no longer exists")
    if user.status != "active" or not user.is_active:
        raise AppException(401, "USER_SUSPENDED", "Account is not active")
    if session.revoked_at:
        raise AppException(401, "REFRESH_TOKEN_REVOKED", "Session has been revoked")
    if session.expires_at <= utcnow():
        raise AppException(401, "REFRESH_TOKEN_EXPIRED", "Session has expired")
    return session, user


async def cached_pair(
    db: AsyncSession, uid: UUID, sid: UUID, old_hash: str
) -> dict | None:
    """Follow cached rotations only while every successor belongs to an active session."""
    await checked_session(db, uid, sid)
    seen = set()
    while old_hash not in seen:
        seen.add(old_hash)
        cached = await redis.get_json(f"refresh_grace:{sid}:{old_hash}")
        if not cached or cached.get("sid") != str(sid):
            return None
        try:
            rid = UUID(cached["replacement_token_id"])
            pair = cached["token_pair"]
            row = await db.get(RefreshToken, rid, populate_existing=True)
            if not row or row.session_id != sid or row.expires_at <= utcnow():
                return None
            if not secrets.compare_digest(
                row.token_hash, token_hash(pair["refresh_token"])
            ):
                return None
            if not row.is_revoked:
                return {"data": pair}
            if row.revocation_reason != "rotated":
                return None
            old_hash = row.token_hash
        except (KeyError, ValueError, TypeError):
            return None
    return None


async def refresh(raw: str) -> dict:
    """Rotate atomically with grace replay and failure-isolated fallback."""
    claims = decode_token(raw, "refresh")
    uid, sid, digest = UUID(claims["sub"]), UUID(claims["sid"]), token_hash(raw)
    async with transaction() as db:
        cached = await cached_pair(db, uid, sid, digest)
        if cached:
            return cached
    mutex = redis.Mutex(f"lock:refresh:{sid}:{digest}")
    await mutex.acquire()
    try:
        async with transaction() as db:
            session, _ = await checked_session(db, uid, sid)
            cached = await cached_pair(db, uid, sid, digest)
            if cached:
                return cached
            row = await db.scalar(
                select(RefreshToken)
                .where(
                    RefreshToken.id == UUID(claims["jti"]),
                    RefreshToken.session_id == sid,
                    RefreshToken.token_hash == digest,
                )
                .with_for_update()
            )
            if not row or not secrets.compare_digest(row.token_hash, digest):
                raise AppException(
                    401, "TOKEN_INVALID", "Refresh token is not recognized"
                )
            if row.is_revoked:
                if (
                    row.revocation_reason == "rotated"
                    and row.revoked_at
                    and utcnow() - row.revoked_at < timedelta(seconds=30)
                ):
                    raise AppException(
                        503,
                        "REFRESH_TEMPORARILY_UNAVAILABLE",
                        "Refresh result temporarily unavailable; consult shared token store or sign in again",
                        headers={"Retry-After": "1"},
                    )
                raise AppException(
                    401, "REFRESH_TOKEN_REVOKED", "Refresh token is no longer active"
                )
            rid = uuid4()
            pair, expiry = make_pair(uid, sid, rid)
            db.add(
                RefreshToken(
                    id=rid,
                    user_id=uid,
                    session_id=sid,
                    token_hash=token_hash(pair["refresh_token"]),
                    expires_at=expiry,
                    device_info=row.device_info,
                )
            )
            await db.flush()
            result = await db.execute(
                update(RefreshToken)
                .where(
                    RefreshToken.id == row.id,
                    RefreshToken.session_id == sid,
                    RefreshToken.is_revoked.is_(False),
                )
                .values(
                    is_revoked=True,
                    revocation_reason="rotated",
                    revoked_at=utcnow(),
                    replaced_by_token_id=rid,
                )
                .returning(RefreshToken.id)
            )
            if result.scalar_one_or_none() is None:
                raise AppException(
                    503,
                    "REFRESH_TEMPORARILY_UNAVAILABLE",
                    "Concurrent refresh; try again",
                    headers={"Retry-After": "1"},
                )
            session.expires_at = expiry
        await redis.cache_pair(
            str(sid),
            digest,
            dict(sid=str(sid), replacement_token_id=str(rid), token_pair=pair),
        )
        return {"data": pair}
    finally:
        await mutex.release()


async def revoke_sessions(
    db: AsyncSession, uid: UUID, reason: str = "security", sid: UUID | None = None
) -> list[UUID]:
    """Lock sessions in stable order and revoke their active token chains."""
    await lock_user(db, uid)
    q = (
        select(AuthSession)
        .where(AuthSession.user_id == uid)
        .order_by(AuthSession.id)
        .with_for_update()
    )
    if sid:
        q = q.where(AuthSession.id == sid)
    sessions = (await db.scalars(q)).all()
    for row in sessions:
        if not row.revoked_at:
            row.revoked_at, row.revocation_reason = utcnow(), reason
    ids = [s.id for s in sessions]
    if ids:
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.session_id.in_(ids), RefreshToken.is_revoked.is_(False))
            .values(is_revoked=True, revoked_at=utcnow(), revocation_reason=reason)
        )
    return ids


async def logout(principal: Principal, raw: str) -> None:
    """End this session and all predecessor grace mappings, not other devices."""
    claims = decode_token(raw, "refresh")
    if claims["sub"] != str(principal.user_id) or claims["sid"] != str(
        principal.session_id
    ):
        # BE-32 (endpoints 2.6): a decodable token bound to another session
        # is a uniform anti-enumeration 401 — it reveals nothing about the
        # other session's existence or state.
        raise AppException(
            401, "REFRESH_TOKEN_MISMATCH", "Token belongs to a different session"
        )
    async with transaction() as db:
        row = await db.scalar(
            select(RefreshToken).where(
                RefreshToken.session_id == principal.session_id,
                RefreshToken.token_hash == token_hash(raw),
            )
        )
        if not row:
            raise AppException(401, "TOKEN_INVALID", "Refresh token is not recognized")
        await revoke_sessions(db, principal.user_id, "logout", principal.session_id)
    await redis.mark_session_revoked(str(principal.session_id))
    await redis.purge_grace(str(principal.session_id))


async def oauth(provider: str, raw: str, device: str | None) -> dict:
    """Verify an external identity and link only a verified email."""
    cfg = get_settings()
    try:
        async with httpx.AsyncClient(timeout=15) as client:
            if provider == "google":
                if not cfg.google_client_id:
                    raise AppException(
                        503, "SERVICE_DEGRADED", "Google login is not configured"
                    )
                response = await client.get(
                    "https://oauth2.googleapis.com/tokeninfo", params={"id_token": raw}
                )
                response.raise_for_status()
                identity = GoogleIdentity.model_validate(response.json())
                if (
                    identity.aud != cfg.google_client_id
                    or identity.iss
                    not in {"accounts.google.com", "https://accounts.google.com"}
                    or identity.exp <= utcnow().timestamp()
                ):
                    raise AppException(401, "TOKEN_INVALID", "Invalid Google identity")
                if not identity.email_verified:
                    raise AppException(
                        403, "EMAIL_NOT_VERIFIED", "Provider email is not verified"
                    )
                pid, email, name, avatar = (
                    identity.sub,
                    identity.email,
                    identity.name,
                    identity.picture,
                )
            else:
                if (
                    not cfg.github_client_id
                    or not cfg.github_client_secret.get_secret_value()
                ):
                    raise AppException(
                        503, "SERVICE_DEGRADED", "GitHub login is not configured"
                    )
                response = await client.post(
                    "https://github.com/login/oauth/access_token",
                    json=dict(
                        client_id=cfg.github_client_id,
                        client_secret=cfg.github_client_secret.get_secret_value(),
                        code=raw,
                    ),
                    headers={"Accept": "application/json"},
                )
                response.raise_for_status()
                token = GitHubToken.model_validate(response.json()).access_token
                headers = {
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/vnd.github+json",
                }
                profile = await client.get(
                    "https://api.github.com/user", headers=headers
                )
                emails = await client.get(
                    "https://api.github.com/user/emails", headers=headers
                )
                profile.raise_for_status()
                emails.raise_for_status()
                github_identity = GitHubIdentity.model_validate(profile.json())
                verified_emails = TypeAdapter(list[GitHubEmail]).validate_python(
                    emails.json()
                )
                primary_email = next(
                    (
                        row.email
                        for row in verified_emails
                        if row.primary and row.verified
                    ),
                    None,
                )
                if not primary_email:
                    raise AppException(
                        400,
                        "OAUTH_EMAIL_MISSING",
                        "No verified primary email is available",
                    )
                email = primary_email
                pid, name, avatar = (
                    str(github_identity.id),
                    github_identity.name,
                    github_identity.avatar_url,
                )
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as exc:
        raise AppException(
            401, "TOKEN_INVALID", "Provider authentication failed"
        ) from exc
    notify_new_provider: str | None = None  # §10.6 owner notification, post-commit
    async with transaction() as db:
        account = await db.scalar(
            select(OAuthAccount).where(
                OAuthAccount.provider == provider, OAuthAccount.provider_user_id == pid
            )
        )
        if account:
            user = await db.get(User, account.user_id)
        else:
            email = email.strip().casefold()
            uid = uuid4()
            created = await db.scalar(
                insert(User)
                .values(
                    id=uid,
                    email=email,
                    full_name=(name or "")[:150],
                    avatar_url=avatar,
                    is_verified=True,
                )
                .on_conflict_do_nothing(index_elements=["email"])
                .returning(User.id)
            )
            user = await db.scalar(
                select(User).where(User.email == email).with_for_update()
            )
            if user is None:
                raise AppException(
                    401, "TOKEN_INVALID", "Unable to link provider account"
                )
            if created:
                stamp = await sync_stamp(db, user.id)
                db.add(UserSetting(user_id=user.id, updated_at=stamp))
            user.is_verified = True
            inserted = await db.scalar(
                insert(OAuthAccount)
                .values(user_id=user.id, provider=provider, provider_user_id=pid)
                .on_conflict_do_nothing(index_elements=["provider", "provider_user_id"])
                .returning(OAuthAccount.user_id)
            )
            if inserted is None:
                # Lost a concurrent race for this identity — it must be the
                # same user's row, otherwise the identity is taken.
                linked = await db.scalar(
                    select(OAuthAccount).where(
                        OAuthAccount.provider == provider,
                        OAuthAccount.provider_user_id == pid,
                    )
                )
                if linked is None or linked.user_id != user.id:
                    raise AppException(
                        401, "TOKEN_INVALID", "Provider identity is already linked"
                    )
            elif not created:
                # §10.6: a NEW provider identity attached to a PRE-EXISTING
                # account is exactly the silent-takeover vector — the owner
                # gets a notification email as soon as the link commits.
                notify_new_provider = user.email
        if user is None:
            raise AppException(401, "TOKEN_INVALID", "Provider account is unavailable")
        session = await issue_session(db, user, device)
    if notify_new_provider is not None:
        email_service.dispatch(
            "oauth_linked", notify_new_provider, provider=provider
        )
    return session
