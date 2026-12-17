"""Authenticated profile, preferences and account lifecycle routes."""

from datetime import date
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response

from app.core.auth import Principal, get_current_user
from app.core.logging import request_id_context
from app.schemas.responses import (
    Envelope,
    ReadingInsightsResponse,
    UsageResponse,
    UserResponse,
    UserSettingResponse,
    UserWithVerificationResponse,
)
from app.schemas.user import (
    AccountDeleteRequest,
    PasswordChangeRequest,
    UserSettingUpdateRequest,
    UserUpdateRequest,
)
from app.services import auth_service, export_service, insight_service, user_service

router = APIRouter(prefix="/users", tags=["Users"])


@router.get(
    "/me", response_model=Envelope[UserResponse], response_model_exclude_none=False
)
async def profile(current: Principal = Depends(get_current_user)) -> dict:
    """Read the authenticated user's public profile."""
    return await user_service.get_profile(current)


@router.patch("/me/password", response_model=Envelope[None])
async def change_password(
    data: PasswordChangeRequest, current: Principal = Depends(get_current_user)
) -> dict:
    """Change the account password; other devices are signed out (§3.9)."""
    return await auth_service.change_password(
        current, data, request_id_context.get()
    )


@router.patch(
    "/me",
    response_model=Envelope[UserWithVerificationResponse],
    response_model_exclude_none=False,
)
async def update_profile(
    data: UserUpdateRequest, current: Principal = Depends(get_current_user)
) -> dict:
    """Update the profile; an email change re-verifies the new address (BE-19)."""
    return await user_service.update_profile(current, data)


@router.get(
    "/me/usage",
    response_model=Envelope[UsageResponse],
    response_model_exclude_none=False,
)
async def usage(
    period: Literal["day", "week", "month", "hour"] = "day",
    from_: date | None = Query(None, alias="from"),
    to: date | None = None,
    current: Principal = Depends(get_current_user),
) -> dict:
    """Read the authenticated owner's AI usage aggregates (BE-20).

    `day`/`week`/`month` return DAILY rows in the `from`/`to` window (the FE
    groups weeks/months itself); `hour` ignores `from`/`to` and returns
    hourly rows for the rolling last 24 hours (dashboard chart).
    """
    return await user_service.get_usage(current, period, from_, to)


@router.delete("/me", status_code=204)
async def delete_account(
    data: AccountDeleteRequest, current: Principal = Depends(get_current_user)
) -> Response:
    """Delete the account after explicit confirmation."""
    await user_service.delete_account(current, data)
    return Response(status_code=204)


@router.get(
    "/me/reading-insights",
    response_model=Envelope[ReadingInsightsResponse],
    response_model_exclude_none=False,
)
async def reading_insights(
    from_: date | None = Query(None, alias="from"),
    to: date | None = None,
    current: Principal = Depends(get_current_user),
) -> dict:
    """Read rule-based per-domain comprehension insights (BE-24, ADR-018)."""
    return await insight_service.reading_insights(current, from_, to)


@router.get("/me/export", include_in_schema=True)
async def export_data(current: Principal = Depends(get_current_user)) -> Response:
    """Stream the synchronous GDPR export bundle as a JSON attachment (BE-25)."""
    from datetime import datetime, timezone

    bundle = await export_service.build_bundle(current)
    payload = export_service.serialize({"data": bundle})
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S")
    return Response(
        content=payload,
        media_type="application/json",
        headers={
            "Content-Disposition": (
                f'attachment; filename="readhead-export-{stamp}.json"'
            )
        },
    )


@router.get(
    "/me/settings",
    response_model=Envelope[UserSettingResponse],
    response_model_exclude_none=False,
)
async def settings(current: Principal = Depends(get_current_user)) -> dict:
    """Read synchronized settings."""
    return await user_service.get_settings(current)


@router.patch(
    "/me/settings",
    response_model=Envelope[UserSettingResponse],
    response_model_exclude_none=False,
)
async def update_settings(
    data: UserSettingUpdateRequest, current: Principal = Depends(get_current_user)
) -> dict:
    """Apply a version-checked partial update."""
    return await user_service.update_settings(current, data)
