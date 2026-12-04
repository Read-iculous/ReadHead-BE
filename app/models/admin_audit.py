"""Append-only behavioral metadata of administrative actions (BE-27)."""

from typing import Any
from uuid import UUID

from sqlalchemy import ForeignKey, Index, String, desc, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Created, Identity


class AdminAuditLog(Identity, Created, Base):
    """One immutable moderation record; no update or delete API exists."""

    __tablename__ = "admin_audit_logs"
    __table_args__ = (
        Index("idx_admin_audit_actor_created", "actor_user_id", desc("created_at")),
        Index("idx_admin_audit_target", "target_user_id"),
    )
    actor_user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE")
    )
    target_user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(String(50))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, server_default=text("'{}'")
    )
    request_id: Mapped[str | None] = mapped_column(String(64))
