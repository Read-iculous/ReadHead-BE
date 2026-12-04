"""BE-25: GDPR data export bundle, its export rate cap and no-write contract."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from app.models.conversation import Conversation, Message
from app.models.feedback import AiFeedback
from app.models.highlight import Highlight
from app.models.quiz import QuizRecord
from app.models.reading_history import ReadingHistory

EXPORT_URL = "/api/v1/users/me/export"


def questions(count: int) -> list[dict]:
    """A synthetic quiz payload of the requested length."""
    return [
        dict(
            question_id=i,
            question_text=f"Q{i}?",
            options=["A", "B", "C", "D"],
            correct_option=0,
            explanation="e",
        )
        for i in range(1, count + 1)
    ]


async def seed_account_data(
    system: SimpleNamespace, account: dict, page_url: str = "https://example.com/a"
) -> None:
    """One row of every exportable entity for a representative bundle."""
    async with system.db() as db:
        db.add(
            ReadingHistory(
                id=uuid4(),
                user_id=UUID(account["id"]),
                page_url=page_url,
                page_title="A",
                reading_time_seconds=120,
                visited_at=datetime(2026, 1, 5, 10, tzinfo=timezone.utc),
            )
        )
        db.add(
            Highlight(
                id=uuid4(),
                user_id=UUID(account["id"]),
                page_url=page_url,
                highlighted_text="key phrase",
                user_note="note",
                color="yellow",
            )
        )
        conversation = Conversation(
            id=uuid4(),
            user_id=UUID(account["id"]),
            title="Chat",
            page_url=page_url,
            page_title="A",
        )
        db.add(conversation)
        await db.flush()
        assistant_message = Message(
            id=uuid4(),
            conversation_id=conversation.id,
            sender_role="assistant",
            content="Sure",
            created_at=datetime.now(timezone.utc) + timedelta(seconds=5),
        )
        db.add(
            Message(
                id=uuid4(),
                conversation_id=conversation.id,
                sender_role="user",
                content="explain this",
                created_at=datetime.now(timezone.utc),
            )
        )
        db.add(assistant_message)
        db.add(
            QuizRecord(
                id=uuid4(),
                user_id=UUID(account["id"]),
                page_url=page_url,
                questions_payload=questions(5),
                score=4,
                submitted_at=datetime.now(timezone.utc),
            )
        )
        await db.flush()
        db.add(
            AiFeedback(
                id=uuid4(),
                user_id=UUID(account["id"]),
                message_id=assistant_message.id,
                rating="helpful",
            )
        )
        await db.commit()


@pytest.mark.asyncio
async def test_bundle_shape_and_owner_isolation(system) -> None:
    """The bundle contains every entity of the caller and none of anyone else's."""
    account_a = await system.account()
    account_b = await system.account()
    await seed_account_data(system, account_a)
    await seed_account_data(system, account_b, page_url="https://other.org/x")
    response = await system.http.get(EXPORT_URL, headers=account_a["headers"])
    assert response.status_code == 200
    assert 'attachment; filename="readhead-export-' in (
        response.headers["content-disposition"]
    )
    assert response.headers["content-disposition"].endswith('.json"')
    data = response.json()["data"]
    assert set(data) == {
        "exported_at",
        "profile",
        "settings",
        "reading_history",
        "highlights",
        "conversations",
        "quiz_records",
        "ai_feedback",
    }
    assert data["profile"]["email"] == account_a["email"]
    assert len(data["reading_history"]) == 1
    assert data["reading_history"][0]["page_url"] == "https://example.com/a"
    assert len(data["highlights"]) == 1
    assert len(data["conversations"]) == 1
    assert [turn["sender_role"] for turn in data["conversations"][0]["messages"]] == [
        "user",
        "assistant",
    ]
    record = data["quiz_records"][0]
    assert record["total_questions"] == 5
    assert record["score"] == 4
    assert record["is_submitted"] is True
    assert len(data["ai_feedback"]) == 1
    # Owner isolation: nothing from account B leaks into A's bundle.
    assert all(
        row["page_url"] != "https://other.org/x" for row in data["reading_history"]
    )


@pytest.mark.asyncio
async def test_export_is_read_only(system) -> None:
    """Exporting bumps no version and emits no sync event."""
    account = await system.account()
    await seed_account_data(system, account)
    settings_before = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    version_before = settings_before.json()["data"]["version"]
    pull_before = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json={}
    )
    assert pull_before.status_code == 200
    data_before = pull_before.json()["data"]
    exported = await system.http.get(EXPORT_URL, headers=account["headers"])
    assert exported.status_code == 200
    settings_after = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    assert settings_after.json()["data"]["version"] == version_before
    pull_after = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json={}
    )
    data_after = pull_after.json()["data"]
    # The export is a pure read: the pull result after it shows exactly the
    # same entities as before (the opaque cursor itself carries the server
    # clock and legitimately advances).
    assert data_after["updated_conversations"] == data_before["updated_conversations"]
    assert data_after["updated_highlights"] == data_before["updated_highlights"]
    assert data_after["updated_settings"] == data_before["updated_settings"]


@pytest.mark.asyncio
async def test_export_rate_capped_at_five_per_minute(system) -> None:
    """The dedicated export cap returns 429 with Retry-After on the 6th call."""
    account = await system.account()
    for _ in range(5):
        response = await system.http.get(EXPORT_URL, headers=account["headers"])
        assert response.status_code == 200
    sixth = await system.http.get(EXPORT_URL, headers=account["headers"])
    assert sixth.status_code == 429
    assert sixth.json()["code"] == "RATE_LIMIT_EXCEEDED"
    assert "Retry-After" in sixth.headers
    blocked = await system.http.get(EXPORT_URL, headers=account["headers"])
    assert blocked.status_code == 429


@pytest.mark.asyncio
async def test_export_cap_is_independent_of_general_bucket(system) -> None:
    """Once the export cap is exhausted, other user endpoints stay unaffected."""
    account = await system.account()
    for _ in range(6):
        await system.http.get(EXPORT_URL, headers=account["headers"])
    profile = await system.http.get("/api/v1/users/me", headers=account["headers"])
    assert profile.status_code == 200
    settings = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    assert settings.status_code == 200


@pytest.mark.asyncio
async def test_empty_account_exports_empty_arrays(system) -> None:
    """A fresh account exports a well-formed bundle with empty collections."""
    account = await system.account()
    response = await system.http.get(EXPORT_URL, headers=account["headers"])
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["reading_history"] == []
    assert data["highlights"] == []
    assert data["conversations"] == []
    assert data["quiz_records"] == []
    assert data["ai_feedback"] == []
    assert data["profile"]["email"] == account["email"]
    assert data["settings"] is not None


@pytest.mark.asyncio
async def test_deleted_conversations_and_highlights_are_excluded(system) -> None:
    """Tombstones are sync metadata, not user content: only live rows export."""
    account = await system.account()
    await seed_account_data(system, account)
    async with system.db() as db:
        from sqlalchemy import update

        await db.execute(
            update(Conversation)
            .where(Conversation.user_id == UUID(account["id"]))
            .values(is_deleted=True)
        )
        await db.execute(
            update(Highlight)
            .where(Highlight.user_id == UUID(account["id"]))
            .values(is_deleted=True)
        )
        await db.commit()
    response = await system.http.get(EXPORT_URL, headers=account["headers"])
    data = response.json()["data"]
    assert data["conversations"] == []
    assert data["highlights"] == []
    # Non-tombstoned entities still export.
    assert len(data["reading_history"]) == 1


@pytest.mark.asyncio
async def test_privacy_mode_data_is_naturally_absent(system) -> None:
    """Privacy-Mode ephemeral data has no rows, so the bundle only has old data."""
    account = await system.account()
    await seed_account_data(system, account)
    version = (
        await system.http.get("/api/v1/users/me/settings", headers=account["headers"])
    ).json()["data"]["version"]
    enabled = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=version, privacy_mode_enabled=True),
    )
    assert enabled.status_code == 200
    response = await system.http.get(EXPORT_URL, headers=account["headers"])
    assert response.status_code == 200
    data = response.json()["data"]
    # Previously persisted rows still export; no private-mode rows can exist.
    assert len(data["reading_history"]) == 1
    assert len(data["conversations"]) == 1


@pytest.mark.asyncio
async def test_size_warning_appended_for_large_bundles(
    system, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A threshold below the serialized size adds the size_warning note."""
    from app.core.config import get_settings
    from app.services import export_service

    account = await system.account()
    await seed_account_data(system, account)
    # The API path at default threshold stays warning-free at this size.
    response = await system.http.get(EXPORT_URL, headers=account["headers"])
    assert "size_warning" not in response.json()["data"]
    settings = get_settings()
    monkeypatch.setattr(
        settings, "export_size_warning_bytes", 10  # 10 bytes: always exceeded
    )
    bundle = await export_service.build_bundle(
        SimpleNamespace(user_id=UUID(account["id"]))
    )
    assert "size_warning" in bundle
    assert "file download" in bundle["size_warning"]
