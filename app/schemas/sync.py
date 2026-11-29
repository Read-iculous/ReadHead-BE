"""Bounded multi-device pull/push contracts."""

from typing import Literal
from uuid import UUID

from pydantic import Field, model_validator

from app.schemas.common import PostgresText, RequestModel


class SyncPullRequest(RequestModel):
    """One server-issued opaque position/checkpoint cursor."""

    cursor: str | None = Field(None, max_length=2048)
    limit: int = Field(100, ge=1, le=100)


class SyncConversationCreate(RequestModel):
    """Client-provided conversation fields for a sync `create` mutation."""

    title: PostgresText = Field(min_length=1, max_length=255)
    page_url: PostgresText | None = Field(None, max_length=8192)
    page_title: PostgresText | None = Field(None, max_length=500)
    reading_session_id: UUID | None = None


class SyncMutation(RequestModel):
    """A versioned mutation; only explicitly mutable fields are accepted."""

    entity_type: Literal["conversation", "highlight", "settings"]
    action: Literal["update", "delete", "create"]
    entity_id: UUID
    base_version: int | None = Field(None, ge=1)
    payload: dict = Field(default_factory=dict)

    @model_validator(mode="after")
    def version_requirements(self) -> "SyncMutation":
        """A create inserts a fresh server version; update/delete lock one."""
        if self.action == "create":
            if self.base_version is not None:
                raise ValueError("create mutations must not carry a base_version")
        elif self.base_version is None:
            raise ValueError("update/delete mutations require base_version >= 1")
        return self


class SyncPushRequest(RequestModel):
    """Atomic batch of local non-AI mutations."""

    mutations: list[SyncMutation] = Field(min_length=1, max_length=100)
