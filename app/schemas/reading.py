"""Reading history and highlight payloads."""

from typing import Literal

from pydantic import Field

from app.schemas.common import PageSource, PostgresText, RequestModel
from app.schemas.responses import PublicModel


class ReadingHistoryCreate(PageSource):
    """Record one reading visit outside Privacy Mode."""

    page_title: PostgresText | None = Field(None, max_length=500)
    reading_time_seconds: int = Field(0, ge=0, le=86400)
    cached_summary: PostgresText | None = Field(None, max_length=100000)


class ProactiveDismissRequest(PageSource):
    """Dismiss insight-type suggestions for the page's domain for 24h."""


class HighlightPatchRequest(RequestModel):
    """Editable highlight fields; at least one must be supplied (§7.9a)."""

    user_note: PostgresText | None = Field(None, max_length=10000)
    color: Literal["yellow", "green", "blue", "pink"] | None = None


class ConversationRenameRequest(RequestModel):
    """Rename payload; the title must be 1-255 characters (§7.3b)."""

    title: PostgresText = Field(min_length=1, max_length=255)


class BulkDeleteResponse(PublicModel):
    """Bulk conversation delete outcome (§7.3a)."""

    deleted_count: int
    skipped_streaming: int


class HighlightCreate(PageSource):
    """An explicit user save that is permitted in Privacy Mode."""

    highlighted_text: PostgresText = Field(min_length=1, max_length=10000)
    user_note: PostgresText | None = Field(None, max_length=10000)
    color: Literal["yellow", "green", "blue", "pink"] = "yellow"
