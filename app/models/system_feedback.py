"""User-submitted system feedback (suggestions / bug reports) — F-FDBK.

Distinct from `ai_feedback` (per-message AI ratings, BR-15): this is the
free-form "gửi phản hồi hệ thống" channel from the Web Portal account
page, triaged by admins.
"""

from uuid import UUID

from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Created, Identity, Updated

# Triage lifecycle: open → (read) → resolved. Admin-mutable only.
STATUS_VALUES = ("open", "read", "resolved")
CATEGORY_VALUES = ("bug", "suggestion", "question", "other")


class SystemFeedback(Identity, Created, Updated, Base):
    """One free-form feedback submission from an authenticated user."""

    __tablename__ = "system_feedback"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    category: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(Text)
    page_url: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="open")
