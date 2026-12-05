"""Single-use hashed email tokens for verification and password reset (BE-19).

The plaintext 256-bit URL-safe token exists only inside the emailed link; the
database stores exclusively its SHA-256 hex digest (schema §2.13/§2.14).
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Created, Identity


class EmailVerificationToken(Identity, Created, Base):
    """One issued email-verification link usable once before its TTL."""

    __tablename__ = "email_verification_tokens"
    __table_args__ = (
        Index("idx_email_verification_tokens_user", "user_id"),
        Index("idx_email_verification_tokens_hash", "token_hash", unique=True),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(255), unique=True)
    # Address this link was issued for: NULL = registration verification of the
    # account email; set = the pending_email of an in-flight email change
    # (§2.11: a superseded change's link becomes inert because this no longer
    # matches the user's current pending_email).
    pending_email: Mapped[str | None] = mapped_column(String(255))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PasswordResetToken(Identity, Created, Base):
    """One issued password-reset link usable once before its TTL."""

    __tablename__ = "password_reset_tokens"
    __table_args__ = (
        Index("idx_password_reset_tokens_user", "user_id"),
        Index("idx_password_reset_tokens_hash", "token_hash", unique=True),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(255), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
