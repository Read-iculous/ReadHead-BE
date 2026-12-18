"""Explicit public response schemas; secret ORM fields cannot escape these boundaries."""

from datetime import datetime
from typing import Generic, Literal, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

T = TypeVar("T")


class ApiErrorResponse(BaseModel):
    """Document the shared error envelope and optional domain-specific metadata."""

    model_config = ConfigDict(extra="allow")

    detail: str
    code: str
    field: str | None = None


class PublicModel(BaseModel):
    """Serialize only declared public attributes."""

    model_config = ConfigDict(from_attributes=True)


class Envelope(BaseModel, Generic[T]):
    """Standard single-resource success envelope."""

    data: T
    message: str | None = None


class PageData(BaseModel, Generic[T]):
    """Bounded list metadata nested inside data."""

    items: list[T]
    total: int
    page: int
    page_size: int
    total_pages: int


class TokenResponse(PublicModel):
    """Public JWT pair; hashes/session metadata remain internal."""

    access_token: str
    refresh_token: str
    token_type: Literal["bearer"]
    expires_in: int


class UserResponse(PublicModel):
    """Account profile without hashes or server-only sync clock."""

    id: UUID
    email: str
    full_name: str | None
    avatar_url: str | None = None
    role: str
    status: str
    is_verified: bool
    created_at: datetime
    linked_accounts: list[str] = Field(default_factory=list)
    # Dual-auth UI (BE-29): whether the account has a password at all —
    # drives the change vs first-time-set form. The hash itself never leaves.
    has_password: bool = True


class UserWithVerificationResponse(UserResponse):
    """Profile carrying the fire-and-forget verification mail outcome (BE-19)."""

    verification_email_sent: bool | None = None


class ApiKeyResponse(PublicModel):
    """Masked vault metadata only."""

    id: UUID
    provider: str
    base_url: str | None = None
    key_hint: str
    is_active: bool
    last_validated_at: datetime | None
    created_at: datetime
    updated_at: datetime


class UserSettingResponse(PublicModel):
    """Versioned user configuration."""

    id: UUID
    default_provider: str | None
    default_model: str
    target_language: str
    ui_language: str
    # BE-37: UI theme ("light"/"dark").
    ui_theme: str
    explanation_level: str
    accessibility_profile: dict
    proactive_assistance_enabled: bool
    proactive_sensitivity: str
    data_protection_mode: bool
    privacy_mode_enabled: bool
    # BE-35: audience persona + per-feature assist toggles.
    persona: str
    dwell_tracking_enabled: bool
    gaze_assist_enabled: bool
    # BE-36: Spec v2 chat-surface presentation + auto-quiz opt-in.
    presentation_mode: str
    auto_quiz_enabled: bool
    # Per-feature assist toggle: FE-13 quiz completion prompt opt-out.
    quiz_prompt_enabled: bool
    # BE-38: pretext Reader overlay (on-demand page re-render).
    rerender_enabled: bool
    rerender_config: dict
    blacklisted_domains: list[str]
    version: int
    updated_at: datetime


class UsageItemResponse(PublicModel):
    """One usage aggregate row scoped to the requesting owner (BE-20).

    `date` is the UTC calendar day for day/week/month windows, or the ISO
    UTC hour (`2026-12-16T14:00:00+00:00`) for the rolling 24h `period=hour`
    chart — hence `str`, not `date`: a strict `date` rejects datetimes with
    non-zero time (ResponseValidationError 500 with real hourly data).
    """

    date: str
    provider: str
    model: str
    request_count: int
    input_tokens: int
    output_tokens: int


class UsageResponse(PublicModel):
    """Bounded-window aggregate response (endpoints §3.6)."""

    period: str
    items: list[UsageItemResponse]


class TopDomainResponse(PublicModel):
    """One host-normalized visit aggregate row (BE-24, endpoints §7.10)."""

    domain: str
    visits: int
    reading_time_seconds: int


class RecentVisitResponse(PublicModel):
    """One latest visit inside the requested range (BE-24, endpoints §7.10)."""

    id: UUID
    page_url: str
    page_title: str | None
    reading_time_seconds: int
    visited_at: datetime


class ReadingStatsResponse(PublicModel):
    """On-the-fly reading statistics for a bounded date range (BE-24)."""

    articles_count: int
    total_reading_time_seconds: int
    top_domains: list[TopDomainResponse]
    recent: list[RecentVisitResponse]


class DomainInsightResponse(PublicModel):
    """One rule-based per-domain comprehension insight (BE-24, §3.8, ADR-018)."""

    domain: str
    avg_quiz_score: float | None
    quiz_trend: Literal["improving", "stable", "declining"]
    assist_request_rate: float
    difficulty_signal: Literal["none", "low", "medium", "high"]
    sample_size: int
    has_sufficient_data: bool


class ReadingInsightsResponse(PublicModel):
    """Envelope payload of per-domain insight items (BE-24, endpoints §3.8)."""

    items: list[DomainInsightResponse]


class ConversationResponse(PublicModel):
    """Owned conversation metadata, never loaded ORM relationships."""

    id: UUID
    title: str
    page_url: str | None
    page_title: str | None
    reading_session_id: UUID | None
    version: int
    is_deleted: bool
    created_at: datetime
    updated_at: datetime


class MessageResponse(PublicModel):
    """Immutable turn and conservative attribution metadata."""

    id: UUID
    sender_role: str
    content: str
    selected_context: str | None
    provider_used: str | None
    model_used: str | None
    is_grounded: bool
    uncertainty_flag: bool
    grounding_notes: str | None
    created_at: datetime


class HighlightResponse(PublicModel):
    """Versioned explicit saved selection."""

    id: UUID
    page_url: str
    highlighted_text: str
    user_note: str | None
    color: str
    version: int
    is_deleted: bool
    created_at: datetime
    updated_at: datetime


class ReadingHistoryResponse(PublicModel):
    """Recorded reading visit outside Privacy Mode."""

    id: UUID
    page_url: str
    page_title: str | None
    cached_summary: str | None
    reading_time_seconds: int
    visited_at: datetime
