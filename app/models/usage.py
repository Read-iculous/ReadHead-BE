"""Aggregate per-user daily AI usage metadata (BE-20, ADR-016).

Pure counters: no message IDs, URLs, prompts or response content, so Privacy
Mode stays fully compatible while still recording aggregate usage.
"""

from datetime import date, datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Identity


class UsageDaily(Identity, Base):
    """One upsert-incremented aggregate row per (user, date, provider, model)."""

    __tablename__ = "usage_daily"
    __table_args__ = (UniqueConstraint("user_id", "date", "provider", "model"),)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    date: Mapped[date] = mapped_column(Date)
    provider: Mapped[str] = mapped_column(String(50))
    model: Mapped[str] = mapped_column(String(100))
    request_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class UsageHourly(Identity, Base):
    """One upsert-incremented aggregate row per (user, UTC hour, provider, model).

    Powers the dashboard "last 24 hours" hourly usage chart (owner request
    2026-12-16). Same pure-counter shape as `UsageDaily` — no message IDs,
    prompts or response content, so Privacy Mode stays fully compatible.
    """

    __tablename__ = "usage_hourly"
    __table_args__ = (
        UniqueConstraint("user_id", "bucket_hour", "provider", "model"),
    )
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    # UTC hour floor — minutes/seconds are always zero.
    bucket_hour: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    provider: Mapped[str] = mapped_column(String(50))
    model: Mapped[str] = mapped_column(String(100))
    request_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0"
    )
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    output_tokens: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
