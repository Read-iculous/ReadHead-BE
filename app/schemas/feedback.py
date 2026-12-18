"""Voluntary diagnostic feedback shared with administrators + the F-FDBK
system-feedback channel (portal account page)."""

from typing import Literal
from uuid import UUID

from pydantic import Field

from app.schemas.common import PostgresText, RequestModel


class AiFeedbackCreateRequest(RequestModel):
    """One rating on an owned assistant message."""

    message_id: UUID
    rating: Literal["helpful", "unhelpful"]
    report_reason: Literal["inaccurate", "hallucination", "harmful", "other"] | None = (
        None
    )
    comment: PostgresText | None = Field(None, max_length=4000)


SystemFeedbackCategory = Literal["bug", "suggestion", "question", "other"]


class SystemFeedbackCreateRequest(RequestModel):
    """One free-form submission from the account page.

    `page_url` is optional context the FE attaches so admins can reproduce
    a reported issue; it is length-bounded and stored verbatim (never a
    prompt — Privacy Mode does not suppress it).
    """

    category: SystemFeedbackCategory = "other"
    message: PostgresText = Field(min_length=5, max_length=4000)
    page_url: PostgresText | None = Field(None, max_length=2048)


class SystemFeedbackStatusUpdateRequest(RequestModel):
    """Admin triage mutation — the status is never user-writable."""

    status: Literal["open", "read", "resolved"]
