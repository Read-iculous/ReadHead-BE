"""Administrator-only account moderation and sanitized operational views."""

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.core.auth import Principal, require_admin
from app.core.logging import request_id_context
from app.schemas.admin import UserStatusUpdateRequest
from app.schemas.common import PostgresText
from app.schemas.responses import Envelope
from app.services import admin_service

router = APIRouter(prefix="/admin", tags=["Administration"])


@router.get("/telemetry")
async def telemetry(
    timeframe: Literal["24h", "7d", "30d"] = "24h",
    current: Principal = Depends(require_admin),
) -> dict:
    """Read aggregate request, provider and error metrics."""
    return await admin_service.telemetry(current, timeframe)


@router.get("/users")
async def users(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    status: Literal["active", "suspended", "banned"] | None = None,
    search: PostgresText | None = Query(None, max_length=255),
    current: Principal = Depends(require_admin),
) -> dict:
    """List account metadata; literal-substring search (BE-27, §9.2)."""
    return await admin_service.list_users(current, page, page_size, status, search)


@router.patch("/users/{id}/status")
async def status(
    id: UUID, data: UserStatusUpdateRequest, current: Principal = Depends(require_admin)
) -> dict:
    """Suspend, ban or reactivate another account."""
    return await admin_service.set_status(
        current, id, data, request_id_context.get()
    )


@router.post(
    "/users/{id}/send-reset-link",
    response_model=Envelope[None],
    response_model_exclude_none=False,
)
async def send_reset_link(
    id: UUID, current: Principal = Depends(require_admin)
) -> dict:
    """Email a password reset link to one target account (BE-19, §9.5)."""
    return await admin_service.send_reset_link(current, id, request_id_context.get())


@router.get("/feedback")
async def feedback(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    rating: Literal["helpful", "unhelpful"] | None = Query(None),
    report_reason: Literal["inaccurate", "hallucination", "harmful", "other"] | None = Query(None),
    current: Principal = Depends(require_admin),
) -> dict:
    """Read voluntary feedback after PII redaction, filterable by rating/reason."""
    return await admin_service.feedback(
        current, page, page_size, rating=rating, report_reason=report_reason
    )


@router.get("/audit-logs")
async def audit_logs(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    action: Literal[
        "user_status_changed", "password_reset_link_sent", "role_promoted_cli"
    ] | None = None,
    target_user_id: UUID | None = None,
    current: Principal = Depends(require_admin),
) -> dict:
    """Read the append-only moderation trail (BE-27, §9.6)."""
    return await admin_service.audit_logs(
        current, page, page_size, action, target_user_id
    )
