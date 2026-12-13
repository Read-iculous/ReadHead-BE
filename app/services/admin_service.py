"""Administrative moderation and aggregate telemetry without reading content."""

import logging
from uuid import UUID

from redis.exceptions import RedisError, ResponseError
from sqlalchemy import func, select

from app.core import redis
from app.core.auth import Principal
from app.core.database import transaction
from app.core.exceptions import AppException
from app.core.limiter import enforce_email_budget
from app.core.privacy.pii_detector import inspect
from app.models.admin_audit import AdminAuditLog
from app.models.feedback import AiFeedback
from app.models.user import User
from app.schemas.admin import UserStatusUpdateRequest
from app.services.auth_service import _create_reset_token, revoke_sessions
from app.services.common import paginate

AUDIT_FIELDS = (
    "id",
    "actor_user_id",
    "target_user_id",
    "action",
    "details",
    "request_id",
    "created_at",
)


def _write_audit(
    db, actor: UUID, target: UUID | None, action: str, details: dict, request_id: str | None
) -> None:
    """Append one audit row inside the caller's transaction (BE-27, ADR-019)."""
    db.add(
        AdminAuditLog(
            actor_user_id=actor,
            target_user_id=target,
            action=action,
            details=details,
            request_id=request_id,
        )
    )


async def send_reset_link(principal: Principal, uid: UUID, request_id: str | None) -> dict:
    """Trigger a neutral reset email under the shared per-address budget (§9.5)."""
    from app.core.config import get_settings
    from app.services.email_service import dispatch as dispatch_email

    token = None
    kind = ""
    async with transaction() as db:
        user = await db.scalar(select(User).where(User.id == uid))
        if not user:
            raise AppException(404, "USER_NOT_FOUND", "User not found")
        await enforce_email_budget(
            user.email, get_settings().verification_resend_limit_per_hour
        )
        if user.hashed_password:
            token = await _create_reset_token(db, user.id)
            kind = "reset"
        else:
            # OAuth-only target: informational email, no reset token issued.
            kind = "oauth_no_password"
    if token:
        dispatch_email("reset", user.email, token)
    else:
        dispatch_email(kind, user.email)
    # One audit row per successful dispatch, with the HTTP correlation id.
    async with transaction() as db:
        _write_audit(
            db,
            principal.user_id,
            uid,
            "password_reset_link_sent",
            {"email_kind": kind, "token_issued": token is not None},
            request_id,
        )
    return {
        "data": None,
        "message": "If that account exists, a reset link has been sent.",
    }


async def list_users(
    principal: Principal,
    page: int,
    page_size: int,
    status: str | None,
    search: str | None = None,
) -> dict:
    """Paginated account metadata with literal-substring search (§9.2)."""
    async with transaction() as db:
        q = select(User)
        if status:
            q = q.where(User.status == status)
        if search:
            # Literal match: wildcards are escaped before the bound ILIKE,
            # and backslash itself is doubled per the SQL standard.
            escaped = (
                search.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
            )
            pattern = f"%{escaped}%"
            q = q.where(
                User.email.ilike(pattern, escape="\\")
                | User.full_name.ilike(pattern, escape="\\")
            )
        return await paginate(
            db,
            q.order_by(User.created_at.desc(), User.id),
            ("id", "email", "full_name", "role", "status", "created_at"),
            page,
            page_size,
        )


async def set_status(
    principal: Principal,
    uid: UUID,
    data: UserStatusUpdateRequest,
    request_id: str | None = None,
) -> dict:
    """Revoke every session on suspension; reactivation never revives old tokens."""
    if uid == principal.user_id:
        raise AppException(
            400,
            "CANNOT_MODIFY_SELF_STATUS",
            "Administrators cannot modify their own status",
        )
    async with transaction() as db:
        user = await db.scalar(select(User).where(User.id == uid).with_for_update())
        if not user:
            raise AppException(404, "USER_NOT_FOUND", "User not found")
        old_status = user.status
        if data.status != "active" and user.role == "admin":
            # Last-admin protection (§9.3): count active administrators
            # excluding the target under the target's row lock.
            active_admins = await db.scalar(
                select(func.count())
                .select_from(User)
                .where(
                    User.role == "admin",
                    User.status == "active",
                    User.id != uid,
                )
            )
            if not active_admins:
                raise AppException(
                    400,
                    "LAST_ADMIN_LOCKOUT",
                    "Suspending or banning the last active administrator is rejected",
                )
        user.status = data.status
        user.is_active = data.status == "active"
        from app.core.security import utcnow

        user.updated_at = utcnow()
        sids = await revoke_sessions(db, uid) if data.status != "active" else []
        # The audit row commits atomically with the status update — a
        # rollback removes both, so no orphan audit entries exist.
        _write_audit(
            db,
            principal.user_id,
            uid,
            "user_status_changed",
            {"old_status": old_status, "new_status": data.status},
            request_id,
        )
    await sync_user_revocation_marker(uid)
    for sid in sids:
        # Reactivation clears only the user marker; old sessions stay revoked.
        await redis.mark_session_revoked(str(sid))
        await redis.purge_grace(str(sid))
    return {"data": dict(user_id=uid, new_status=data.status)}


async def audit_logs(
    principal: Principal,
    page: int,
    page_size: int,
    action: str | None,
    target_user_id: UUID | None,
) -> dict:
    """Paginated moderation trail, newest first (§9.6)."""
    async with transaction() as db:
        q = select(AdminAuditLog)
        if action:
            q = q.where(AdminAuditLog.action == action)
        if target_user_id is not None:
            q = q.where(AdminAuditLog.target_user_id == target_user_id)
        return await paginate(
            db,
            q.order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id),
            AUDIT_FIELDS,
            page,
            page_size,
        )


async def sync_user_revocation_marker(uid: UUID) -> None:
    """Publish the latest committed status while excluding concurrent status writers."""
    async with transaction() as db:
        # A delayed publisher must not replay its request's obsolete status. Keep
        # this lock through Redis I/O so a newer DB update cannot overtake it.
        user = await db.scalar(select(User).where(User.id == uid).with_for_update())
        if user is not None and user.status == "active" and user.is_active:
            try:
                await redis.client.delete(f"revoked_users:{uid}")
            except RedisError:
                pass
        else:
            # Missing users have been deleted and must remain revoked as well.
            await redis.mark(f"revoked_users:{uid}")


async def feedback(
    principal: Principal,
    page: int,
    page_size: int,
    rating: str | None = None,
    report_reason: str | None = None,
) -> dict:
    """Return voluntary feedback with heuristic redaction before presentation.

    Optional exact-match filters (`rating`, `report_reason`) narrow the stream
    so admins can review a specific facet, e.g. only hallucination reports.
    """
    async with transaction() as db:
        stmt = select(AiFeedback).order_by(AiFeedback.created_at.desc(), AiFeedback.id)
        if rating is not None:
            stmt = stmt.where(AiFeedback.rating == rating)
        if report_reason is not None:
            stmt = stmt.where(AiFeedback.report_reason == report_reason)
        result = await paginate(
            db,
            stmt,
            ("id", "message_id", "rating", "report_reason", "comment", "created_at"),
            page,
            page_size,
        )
        for row in result["data"]["items"]:
            if row["comment"]:
                row["comment"] = inspect(row["comment"])[1]
        return result


async def telemetry(principal: Principal, timeframe: str) -> dict:
    """Read time-bucketed aggregate counters, never per-user conversations."""
    import time

    minutes = {"24h": 1440, "7d": 10080, "30d": 43200}[timeframe]
    end = int(time.time() // 60)
    totals: dict[str, float] = dict(
        requests=0,
        errors=0,
        latency_ms=0,
        openai=0,
        gemini=0,
        claude=0,
        errors_429=0,
        errors_401=0,
        errors_504=0,
    )
    try:
        for start in range(end - minutes + 1, end + 1, 500):
            async with redis.client.pipeline(transaction=False) as pipe:
                for minute in range(start, min(start + 500, end + 1)):
                    pipe.hgetall(f"metrics:{minute}")
                try:
                    rows = await pipe.execute()
                except ResponseError as exc:
                    # One poisoned bucket (a non-hash key under metrics:*) must
                    # not take the whole timeframe down — skip it and keep the
                    # healthy aggregate. Redis being DOWN still degrades below.
                    logging.getLogger(__name__).warning(
                        "telemetry_bucket_skipped reason=%s", exc
                    )
                    continue
                for row in rows:
                    for key in totals:
                        totals[key] += float(row.get(key, 0))
    except RedisError as exc:
        raise AppException(
            503, "SERVICE_DEGRADED", "Telemetry counters are unavailable"
        ) from exc
    count = totals["requests"]
    providers = sum(totals[p] for p in ("openai", "gemini", "claude"))
    return {
        "data": dict(
            total_requests=int(count),
            provider_split={
                p: totals[p] / providers if providers else 0
                for p in ("openai", "gemini", "claude")
            },
            error_rate=totals["errors"] / count if count else 0,
            # Per-timeframe rates derived from the per-status minute-bucket
            # counters; the total error_rate is unchanged (§9.1, BE-27).
            error_breakdown={
                "rate_limit": totals["errors_429"] / count if count else 0,
                "unauthorized": totals["errors_401"] / count if count else 0,
                "upstream_timeout": totals["errors_504"] / count if count else 0,
            },
            avg_latency_ms=totals["latency_ms"] / count if count else 0,
        )
    }
