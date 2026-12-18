"""Comprehension generation and single-attempt grading routes."""

import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.core.auth import Principal, get_current_user
from app.core.exceptions import AppException
from app.schemas.quiz import QuizGenerateRequest, QuizSubmitRequest
from app.services import quiz_service

router = APIRouter(prefix="/quiz", tags=["Comprehension Quizzes"])


@router.post("/generate")
async def generate(
    data: QuizGenerateRequest, current: Principal = Depends(get_current_user)
) -> dict:
    """Generate grounded questions with hidden answers."""
    return await quiz_service.generate(current, data)


@router.post("/{quiz_id}/submit")
async def submit(
    quiz_id: UUID,
    data: QuizSubmitRequest,
    current: Principal = Depends(get_current_user),
) -> dict:
    """Grade exactly one attempt for an owned quiz."""
    return await quiz_service.submit(current, quiz_id, data)


@router.get("")
async def history(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    start: datetime.date | None = Query(None, alias="from"),
    end: datetime.date | None = Query(None, alias="to"),
    domain: str | None = Query(None, min_length=1, max_length=255),
    status: Literal["submitted", "unsubmitted", "all"] = "all",
    current: Principal = Depends(get_current_user),
) -> dict:
    """Paginated persistent quiz history (BE-22, endpoints §6.3)."""
    return await quiz_service.history(
        current, page, page_size, start, end, domain, status
    )


@router.get("/stats")
async def stats(
    start: datetime.date | None = Query(None, alias="from"),
    end: datetime.date | None = Query(None, alias="to"),
    bucket: Literal["day", "hour"] = Query("day"),
    date_: datetime.date | None = Query(None, alias="date"),
    tz_offset_minutes: int = Query(0, ge=-840, le=840),
    current: Principal = Depends(get_current_user),
) -> dict:
    """Submitted-only quiz aggregates (BE-22, endpoints §6.4).

    `bucket=day` groups by calendar day and REQUIRES `from`/`to`;
    `bucket=hour` returns hourly buckets — with `date` set, the 24 UTC
    buckets covering that LOCAL calendar day shifted by `tz_offset_minutes`
    (F-MODEL-3, diag 2026-12-19), else the rolling last 24 hours.
    """
    if bucket == "day" and (start is None or end is None):
        raise AppException(
            422, "VALIDATION_ERROR", "bucket=day requires both from and to"
        )
    return await quiz_service.stats(
        current, start, end, bucket, hour_date=date_, tz_offset_minutes=tz_offset_minutes
    )


@router.get("/{quiz_id}")
async def detail(
    quiz_id: UUID,
    current: Principal = Depends(get_current_user),
) -> dict:
    """Owner-only quiz detail with post-submission review (BE-22, §6.5)."""
    return await quiz_service.detail(current, quiz_id)
