"""Synchronous GDPR export bundle built in one bounded read pass (BE-25).

Pure read: no version bumps, no sync events, no writes of any kind. Each
entity is gathered with a single query (messages fetched once with an IN
over conversation ids and grouped in Python — never N+1). Tombstoned
conversations and deleted highlights are sync metadata, not user content,
so only live rows are exported. Privacy-Mode ephemeral data has no rows
and is therefore naturally absent.
"""

import json
from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from sqlalchemy import select

from app.core.auth import Principal
from app.core.config import get_settings
from app.core.database import transaction
from app.core.limiter import enforce_rate
from app.models.conversation import Conversation, Message
from app.models.feedback import AiFeedback
from app.models.highlight import Highlight
from app.models.quiz import QuizRecord
from app.models.reading_history import ReadingHistory
from app.models.user import User
from app.models.user_setting import UserSetting
from app.services.common import SETTINGS_FIELDS


def _entity_rows(rows: Any, columns: tuple[str, ...]) -> list[dict[str, Any]]:
    """Serialize ORM rows through their declared column subset."""
    return [{column: getattr(row, column) for column in columns} for row in rows]


async def build_bundle(principal: Principal) -> dict[str, Any]:
    """Assemble the full export bundle for one account with 8 bounded queries."""
    settings = get_settings()
    await enforce_rate(
        str(principal.user_id), "export", settings.export_requests_per_minute
    )
    async with transaction() as db:
        user = await db.scalar(select(User).where(User.id == principal.user_id))
        if user is None:
            from app.core.exceptions import AppException

            raise AppException(401, "UNAUTHORIZED", "Account no longer exists")
        user_setting = await db.scalar(
            select(UserSetting).where(UserSetting.user_id == principal.user_id)
        )
        history_rows = (
            await db.execute(
                select(ReadingHistory)
                .where(ReadingHistory.user_id == principal.user_id)
                .order_by(ReadingHistory.visited_at.desc(), ReadingHistory.id)
            )
        ).scalars().all()
        highlight_rows = (
            await db.execute(
                select(Highlight)
                .where(
                    Highlight.user_id == principal.user_id,
                    Highlight.is_deleted.is_(False),
                )
                .order_by(Highlight.created_at.desc(), Highlight.id)
            )
        ).scalars().all()
        conversation_rows = (
            await db.execute(
                select(Conversation)
                .where(
                    Conversation.user_id == principal.user_id,
                    Conversation.is_deleted.is_(False),
                )
                .order_by(Conversation.created_at.desc(), Conversation.id)
            )
        ).scalars().all()
        conversation_ids = [row.id for row in conversation_rows]
        message_rows = (
            await db.execute(
                select(Message)
                .where(Message.conversation_id.in_(conversation_ids))
                .order_by(Message.created_at.asc(), Message.id)
            )
        ).scalars().all()
        quiz_rows = (
            await db.execute(
                select(QuizRecord)
                .where(QuizRecord.user_id == principal.user_id)
                .order_by(QuizRecord.created_at.desc(), QuizRecord.id)
            )
        ).scalars().all()
        feedback_rows = (
            await db.execute(
                select(AiFeedback)
                .where(AiFeedback.user_id == principal.user_id)
                .order_by(AiFeedback.created_at.desc(), AiFeedback.id)
            )
        ).scalars().all()

    messages_by_conversation: dict[UUID, list[dict[str, Any]]] = {}
    for message in message_rows:
        messages_by_conversation.setdefault(message.conversation_id, []).append(
            {
                "sender_role": message.sender_role,
                "content": message.content,
                "created_at": message.created_at,
            }
        )
    conversations = []
    for conversation in conversation_rows:
        conversations.append(
            {
                "id": conversation.id,
                "title": conversation.title,
                "page_url": conversation.page_url,
                "created_at": conversation.created_at,
                "messages": messages_by_conversation.get(conversation.id, []),
            }
        )
    quiz_records = [
        dict(
            page_url=row.page_url,
            total_questions=len(row.questions_payload),
            score=row.score,
            is_submitted=row.score is not None,
            created_at=row.created_at,
            submitted_at=row.submitted_at,
        )
        for row in quiz_rows
    ]
    bundle: dict[str, Any] = {
        "exported_at": datetime.now(timezone.utc),
        "profile": {
            "id": user.id,
            "email": user.email,
            "full_name": user.full_name,
            "created_at": user.created_at,
        },
        "settings": (
            {field: getattr(user_setting, field) for field in SETTINGS_FIELDS}
            if user_setting is not None
            else None
        ),
        "reading_history": _entity_rows(
            history_rows,
            ("page_url", "page_title", "reading_time_seconds", "visited_at"),
        ),
        "highlights": _entity_rows(
            highlight_rows,
            (
                "id",
                "page_url",
                "highlighted_text",
                "user_note",
                "color",
                "created_at",
            ),
        ),
        "conversations": conversations,
        "quiz_records": quiz_records,
        "ai_feedback": _entity_rows(
            feedback_rows,
            ("message_id", "rating", "report_reason", "comment", "created_at"),
        ),
    }
    return finalize(bundle, settings.export_size_warning_bytes)


def finalize(bundle: dict[str, Any], threshold: int) -> dict[str, Any]:
    """Attach the size warning when the serialized bundle crosses the threshold."""
    serialized = serialize(bundle)
    if len(serialized.encode("utf-8")) > threshold:
        bundle["size_warning"] = (
            f"Bundle exceeds {max(threshold // (1024 * 1024), 1)} MB; "
            "offer a file download instead of inline rendering."
        )
    return bundle


def serialize(payload: Any) -> str:
    """Canonical JSON serialization with isoformat datetimes and UUIDs."""
    return json.dumps(payload, default=str, ensure_ascii=False)
