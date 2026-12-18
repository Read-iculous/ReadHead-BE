"""Voluntary AI-message feedback (BE-15) + system feedback triage (F-FDBK)."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.auth import Principal
from app.core.database import transaction
from app.core.exceptions import AppException
from app.core.security import utcnow
from app.models.conversation import Conversation, Message
from app.models.feedback import AiFeedback
from app.models.system_feedback import SystemFeedback
from app.schemas.common import public
from app.schemas.feedback import AiFeedbackCreateRequest
from app.services.common import paginate

AI_FEEDBACK_FIELDS = (
    "id",
    "message_id",
    "rating",
    "report_reason",
    "comment",
    "created_at",
    "updated_at",
)

FEEDBACK_FIELDS = (
    "id",
    "user_id",
    "category",
    "message",
    "page_url",
    "status",
    "created_at",
    "updated_at",
)


async def submit(principal: Principal, data: AiFeedbackCreateRequest) -> dict:
    """Upsert one rating only for an owned, live assistant message."""
    async with transaction() as db:
        row = await db.scalar(
            select(Message)
            .join(Conversation)
            .where(
                Message.id == data.message_id,
                Conversation.user_id == principal.user_id,
                Conversation.is_deleted.is_(False),
                Message.sender_role == "assistant",
            )
        )
        if not row:
            raise AppException(404, "MESSAGE_NOT_FOUND", "Assistant message not found")
        values = data.model_dump()
        result = await db.execute(
            insert(AiFeedback)
            .values(user_id=principal.user_id, **values)
            .on_conflict_do_update(
                index_elements=["user_id", "message_id"],
                set_=dict(
                    rating=data.rating,
                    report_reason=data.report_reason,
                    comment=data.comment,
                    updated_at=utcnow(),
                ),
            )
            .returning(AiFeedback)
        )
        return {
            "data": public(
                result.scalar_one(),
                AI_FEEDBACK_FIELDS,
            )
        }


async def submit_system_feedback(principal: Principal, data) -> dict:
    """Create one F-FDBK system feedback row for the authenticated owner."""
    async with transaction() as db:
        row = SystemFeedback(
            user_id=principal.user_id,
            category=data.category,
            message=data.message,
            page_url=data.page_url,
        )
        db.add(row)
        await db.flush()
        return {"data": public(row, FEEDBACK_FIELDS)}


async def list_own_system_feedback(
    principal: Principal, page: int, page_size: int
) -> dict:
    """The owner's own system feedback submissions, newest first."""
    async with transaction() as db:
        stmt = (
            select(SystemFeedback)
            .where(SystemFeedback.user_id == principal.user_id)
            .order_by(SystemFeedback.created_at.desc(), SystemFeedback.id)
        )
        return await paginate(db, stmt, FEEDBACK_FIELDS, page, page_size)


async def admin_list_system_feedback(
    principal: Principal,
    page: int,
    page_size: int,
    status: str | None = None,
    category: str | None = None,
) -> dict:
    """Admin review stream — newest first, filterable by triage state."""
    from app.models.user import User

    async with transaction() as db:
        stmt = select(SystemFeedback).order_by(
            SystemFeedback.created_at.desc(), SystemFeedback.id
        )
        if status is not None:
            stmt = stmt.where(SystemFeedback.status == status)
        if category is not None:
            stmt = stmt.where(SystemFeedback.category == category)
        result = await paginate(db, stmt, FEEDBACK_FIELDS, page, page_size)
        # Enrich with the submitter's email for the review table.
        ids = {row["user_id"] for row in result["data"]["items"]}
        if ids:
            emails = (
                await db.execute(select(User.id, User.email).where(User.id.in_(ids)))
            ).all()
            by_id = {str(uid): mail for uid, mail in emails}
            for row in result["data"]["items"]:
                row["user_email"] = by_id.get(str(row["user_id"]))
        return result


async def admin_update_system_feedback_status(
    principal: Principal, feedback_id: UUID, status: str
) -> dict:
    """Move one submission through the triage lifecycle (admin-only)."""
    from app.models.user import User

    async with transaction() as db:
        row = (
            await db.execute(
                select(SystemFeedback).where(SystemFeedback.id == feedback_id)
            )
        ).scalar_one_or_none()
        if row is None:
            raise AppException(404, "NOT_FOUND", "Feedback not found")
        row.status = status
        row.updated_at = utcnow()
        await db.flush()
        email = (
            await db.execute(select(User.email).where(User.id == row.user_id))
        ).scalar_one_or_none()
        item = public(row, FEEDBACK_FIELDS)
        item["user_email"] = email
        return {"data": item}
