"""User profile, preferences and account data lifecycle."""

import asyncio
from datetime import date, datetime, time, timedelta

from sqlalchemy import func, select

from app.core import redis
from app.core.auth import Principal
from app.core.database import transaction
from app.core.exceptions import AppException
from app.core.security import utcnow, verify_password
from app.models.usage import UsageDaily, UsageHourly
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
        # Dual-auth UI (BE-29): the portal needs to know whether a password
        # exists (change flow) or not (first-time set flow) without ever
        # receiving the hash itself.
        result["has_password"] = user.hashed_password is not None
        return {"data": result}


async def update_profile(principal: Principal, data: UserUpdateRequest) -> dict:
    """Apply a profile write; an email change re-verifies the NEW address (§3.5)."""
    token = None
    changed_email = False
    pending = None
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
            # Grace semantics (§3.5/§2.9): the OLD email remains the login
            # identity; the NEW address is only pending until its verification
            # link is consumed. Re-requesting the same pending address simply
            # issues a fresh link.
            user.pending_email = data.email
            user.is_verified = False
            user.updated_at = utcnow()
            token = await _create_verification_token(
                db, user.id, pending_email=data.email
            )
            changed_email = True
            pending = data.email
        if data.full_name is not None:
            user.full_name = data.full_name
            user.updated_at = utcnow()
        body = public(user, USER_FIELDS)
        body["has_password"] = user.hashed_password is not None
        if user.pending_email:
            # The profile reports the pending new one while a change is in
            # flight (endpoints §3.5 response note).
            body["email"] = user.pending_email
            body["is_verified"] = False
        if changed_email:
            body["verification_email_sent"] = email_configured()
    if token and pending:
        # Fire-and-forget to the PENDING address; mail errors never fail the PATCH.
        dispatch_email("verification", pending, token)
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
                "SETTINGS_VERSION_CONFLICT",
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


async def get_usage(
    principal: Principal,
    period: str,
    start: date | None,
    end: date | None,
    hour_date: date | None = None,
    tz_offset_minutes: int = 0,
) -> dict:
    """Return the owner's AI usage aggregates (BE-20).

    `day`/`week`/`month` → daily rows in the explicit/derived date window
    (FE groups weeks and months itself). `hour` → hourly rows from
    `usage_hourly`; each item's `date` is the ISO UTC hour (owner request
    2026-12-16). Two hour windows:
      - `hour_date` given → the 24 UTC hour buckets covering the user's
        LOCAL calendar day `hour_date` (tz_offset_minutes east of UTC,
        F-MODEL-3 diag 2026-12-19: the old rolling-24h window silently
        dropped yesterday-evening rows once the local clock crossed
        midnight — the "Ngày" line chart went all-zero every morning);
      - otherwise the legacy rolling last 24 hours (backward compat).
    """
    today = utcnow().date()
    if period == "hour":
        if hour_date is not None:
            offset = timedelta(minutes=tz_offset_minutes)
            lower = datetime.combine(hour_date, time.min) - offset
        else:
            lower = utcnow().replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
        async with transaction() as db:
            # Compare NAIVE UTC (same pattern as quiz_service.stats): a raw
            # timestamptz-vs-naive bound is interpreted in the PG SESSION
            # timezone (this host runs UTC+7) — the window silently shifted
            # and dropped rows (diag 2026-12-19, hour rows returned 1/7).
            utc_hour = func.timezone("UTC", UsageHourly.bucket_hour)
            bucket = func.date_trunc("hour", utc_hour).label("hour")
            rows = (
                await db.execute(
                    select(
                        bucket,
                        UsageHourly.provider,
                        UsageHourly.model,
                        func.sum(UsageHourly.request_count).label("request_count"),
                        func.sum(UsageHourly.input_tokens).label("input_tokens"),
                        func.sum(UsageHourly.output_tokens).label("output_tokens"),
                    )
                    .where(
                        UsageHourly.user_id == principal.user_id,
                        utc_hour >= lower,
                        utc_hour < lower + timedelta(hours=24),
                    )
                    .group_by(bucket, UsageHourly.provider, UsageHourly.model)
                    .order_by(bucket, UsageHourly.provider, UsageHourly.model)
                )
            ).all()
        return {
            "data": {
                "period": "hour",
                "items": [
                    dict(
                        date=row.hour.isoformat(),
                        provider=row.provider,
                        model=row.model,
                        request_count=row.request_count,
                        input_tokens=row.input_tokens,
                        output_tokens=row.output_tokens,
                    )
                    for row in rows
                ],
            }
        }
    if start is None and end is None:
        start = today.replace(day=1) if period == "month" else today
        end = today
    elif start is None or end is None:
        anchor = start or end
        assert anchor is not None
        start, end = anchor, anchor
    if (end - start).days > 366:
        raise AppException(
            422, "VALIDATION_ERROR", "Usage range must not exceed 366 days"
        )
    async with transaction() as db:
        rows = (
            await db.execute(
                select(
                    UsageDaily.date,
                    UsageDaily.provider,
                    UsageDaily.model,
                    UsageDaily.request_count,
                    UsageDaily.input_tokens,
                    UsageDaily.output_tokens,
                )
                .where(
                    UsageDaily.user_id == principal.user_id,
                    UsageDaily.date >= start,
                    UsageDaily.date <= end,
                )
                .order_by(UsageDaily.date, UsageDaily.provider, UsageDaily.model)
            )
        ).all()
    return {
        "data": {
            "period": period,
            "items": [
                dict(
                    date=row.date.isoformat(),
                    provider=row.provider,
                    model=row.model,
                    request_count=row.request_count,
                    input_tokens=row.input_tokens,
                    output_tokens=row.output_tokens,
                )
                for row in rows
            ],
        }
    }


async def delete_account(principal: Principal, data: AccountDeleteRequest) -> None:
    """Revoke all sessions and permanently cascade personal data."""
    async with transaction() as db:
        user = await db.scalar(
            select(User).where(User.id == principal.user_id).with_for_update()
        )
        if user is None:
            raise AppException(401, "UNAUTHORIZED", "Account no longer exists")
        if user.role == "admin":
            # F05-C7 (owner 2026-12-12): an admin account cannot delete itself —
            # demotion/removal must go through another admin (file 09 lifecycle).
            raise AppException(
                403,
                "ADMIN_DELETE_FORBIDDEN",
                "Admin accounts cannot delete their own account",
            )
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
