"""User profile, preferences and account data lifecycle."""

import asyncio

from sqlalchemy import select

from app.core import redis
from app.core.auth import Principal
from app.core.database import transaction
from app.core.exceptions import AppException
from app.core.security import utcnow, verify_password
from app.models.user import OAuthAccount, User
from app.schemas.common import public
from app.schemas.user import (
    AccountDeleteRequest,
    UserSettingUpdateRequest,
    UserUpdateRequest,
)
from app.services.auth_service import (
    _create_verification_token,
    revoke_sessions,
)
from app.services.common import (
    SETTINGS_FIELDS,
    USER_FIELDS,
    settings_for,
    settings_values,
    sync_stamp,
)
from app.services.email_service import configured as email_configured
from app.services.email_service import dispatch as dispatch_email


async def get_profile(principal: Principal) -> dict:
    """Return the current profile and provider names without credentials."""
    async with transaction() as db:
        user = await db.get(User, principal.user_id)
        if user is None:
            raise AppException(401, "UNAUTHORIZED", "Account no longer exists")
        result = public(user, USER_FIELDS)
        result["linked_accounts"] = list(
            (
                await db.scalars(
                    select(OAuthAccount.provider).where(OAuthAccount.user_id == user.id)
                )
            ).all()
        )
        return {"data": result}


async def update_profile(principal: Principal, data: UserUpdateRequest) -> dict:
    """Apply a profile write; an email change re-verifies the NEW address (§3.5)."""
    token = None
    changed_email = False
    async with transaction() as db:
        user = await db.scalar(
            select(User).where(User.id == principal.user_id).with_for_update()
        )
        if user is None:
            raise AppException(401, "UNAUTHORIZED", "Account no longer exists")
        if data.email is not None and data.email != user.email:
            if user.hashed_password:
                # OAuth-only accounts skip the check entirely (§3.5).
                if not data.current_password or not await asyncio.to_thread(
                    verify_password,
                    data.current_password.get_secret_value(),
                    user.hashed_password,
                ):
                    raise AppException(
                        401,
                        "INVALID_CREDENTIALS",
                        "Current password verification failed",
                        "current_password",
                    )
            duplicate = await db.scalar(
                select(User.id).where(
                    User.email == data.email, User.id != user.id
                )
            )
            if duplicate:
                raise AppException(
                    409,
                    "EMAIL_ALREADY_EXISTS",
                    "Email is already registered",
                    "email",
                )
            # The new address becomes the pending login identity immediately;
            # login stays gated until its verification completes (§2.9).
            user.email = data.email
            user.is_verified = False
            user.updated_at = utcnow()
            token = await _create_verification_token(db, user.id)
            changed_email = True
        if data.full_name is not None:
            user.full_name = data.full_name
            user.updated_at = utcnow()
        body = public(user, USER_FIELDS)
        if changed_email:
            body["verification_email_sent"] = email_configured()
    if token:
        # Fire-and-forget to the NEW address; mail errors never fail the PATCH.
        dispatch_email("verification", data.email or "", token)
    return {"data": body}


async def get_settings(principal: Principal) -> dict:
    """Read the account's synchronized preferences."""
    async with transaction() as db:
        return {
            "data": public(await settings_for(db, principal.user_id), SETTINGS_FIELDS)
        }


async def update_settings(principal: Principal, data: UserSettingUpdateRequest) -> dict:
    """Apply an optimistic version-checked settings update."""
    async with transaction() as db:
        stamp = await sync_stamp(db, principal.user_id)
        row = await settings_for(db, principal.user_id)
        if row.version != data.version:
            raise AppException(
                409,
                "SYNC_CONFLICT",
                "Settings were changed on another device",
                server_record=public(row, SETTINGS_FIELDS),
                client_version=data.version,
            )
        values = settings_values(
            row, data.model_dump(exclude_unset=True, exclude={"version"})
        )
        for key, value in values.items():
            setattr(row, key, value)
        row.version += 1
        row.updated_at = stamp
        await db.flush()
        return {"data": public(row, SETTINGS_FIELDS)}


async def delete_account(principal: Principal, data: AccountDeleteRequest) -> None:
    """Revoke all sessions and permanently cascade personal data."""
    async with transaction() as db:
        user = await db.scalar(
            select(User).where(User.id == principal.user_id).with_for_update()
        )
        if user is None:
            raise AppException(401, "UNAUTHORIZED", "Account no longer exists")
        if user.hashed_password:
            if not data.password or not await asyncio.to_thread(
                verify_password, data.password.get_secret_value(), user.hashed_password
            ):
                raise AppException(
                    401,
                    "INVALID_CREDENTIALS",
                    "Password confirmation failed",
                    "password",
                )
        # Hold the same user lock as quiz publication until cleanup and deletion finish.
        # Fail before committing deletion if personal cache cleanup cannot be confirmed.
        await redis.purge_private_quizzes(str(user.id))
        sids = await revoke_sessions(db, user.id)
        await db.delete(user)
    await redis.mark(f"revoked_users:{principal.user_id}")
    for sid in sids:
        await redis.purge_grace(str(sid))
