"""Simple profile onboarding for the owner-selected User-ID mode."""

from uuid import uuid4

from pydantic import UUID4, Field, field_validator

from app.schemas.common import PostgresText, RequestModel


class ProfileCreate(RequestModel):
    """A display name plus a client-generated idempotent profile identifier."""

    full_name: PostgresText = Field(min_length=1, max_length=150)
    profile_id: UUID4 = Field(default_factory=uuid4)

    @field_validator("full_name", mode="before")
    @classmethod
    def trim_name(cls, value: object) -> object:
        """Validate the visible name after trimming outer whitespace."""
        return value.strip() if isinstance(value, str) else value
