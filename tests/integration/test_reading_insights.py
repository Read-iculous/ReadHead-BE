"""BE-24: reading stats, comprehension insights and proactive enrichment."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.models.conversation import Conversation, Message
from app.models.quiz import QuizRecord
from app.models.reading_history import ReadingHistory
from tests.integration.provider_wire import ProviderWire

DAY = 14  # a fixed mid-month day inside the requested range
RANGE = dict(from_="2026-01-01", to="2026-12-31")


def qs(count: int) -> list[dict]:
    """A synthetic question payload of the requested length."""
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


async def seed_quiz(
    system: SimpleNamespace,
    account: dict,
    created_at: datetime,
    score: int,
    page_url: str = "https://example.com/article",
    questions: int = 3,
) -> None:
    """Insert one submitted quiz row directly for deterministic aggregates."""
    async with system.db() as db:
        db.add(
            QuizRecord(
                id=uuid4(),
                user_id=UUID(account["id"]),
                page_url=page_url,
                questions_payload=qs(questions),
                score=score,
                user_answers={},
                submitted_at=created_at,
                created_at=created_at,
            )
        )
        await db.commit()


async def seed_visit(
    system: SimpleNamespace,
    account: dict,
    visited_at: datetime,
    page_url: str,
    seconds: int = 60,
) -> None:
    """Insert one visit row directly so visited_at is exact."""
    async with system.db() as db:
        db.add(
            ReadingHistory(
                id=uuid4(),
                user_id=UUID(account["id"]),
                page_url=page_url,
                page_title="T",
                reading_time_seconds=seconds,
                visited_at=visited_at,
            )
        )
        await db.commit()


async def seed_turns(
    system: SimpleNamespace,
    account: dict,
    count: int,
    page_url: str = "https://example.com/article",
) -> None:
    """Insert a live conversation with N user turns for assist aggregation."""
    async with system.db() as db:
        conversation = Conversation(
            id=uuid4(),
            user_id=UUID(account["id"]),
            title="T",
            page_url=page_url,
            page_title="T",
        )
        db.add(conversation)
        await db.flush()
        base = datetime(2026, 1, DAY, 12, tzinfo=timezone.utc)
        for i in range(count):
            db.add(
                Message(
                    id=uuid4(),
                    conversation_id=conversation.id,
                    sender_role="user",
                    content=f"turn {i}",
                    created_at=base + timedelta(minutes=i),
                )
            )
        await db.commit()


async def seed_declining_quizzes(
    system: SimpleNamespace, account: dict, recent_score: int, questions: int
) -> None:
    """Five strong quizzes followed by five weak ones on the same domain.

    Dates are anchored to "now" so the proactive 90-day window covers them.
    """
    now = datetime.now(timezone.utc)
    for i in range(5):
        await seed_quiz(
            system, account, now - timedelta(days=80 - i), 3, questions=3
        )
    for i in range(5):
        await seed_quiz(
            system,
            account,
            now - timedelta(days=10 + i),
            recent_score,
            questions=questions,
        )


def insights_of(response_json: dict, domain: str = "example.com") -> dict:
    """Locate the single insight item for a domain."""
    items = response_json["data"]["items"]
    assert len(items) >= 1
    return next(item for item in items if item["domain"] == domain)


# ---------------------------------------------------------------------------
# GET /reading/history/stats
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stats_empty_range_returns_zeroes(system) -> None:
    account = await system.account()
    response = await system.http.get(
        "/api/v1/reading/history/stats",
        headers=account["headers"],
        params={"from": "2026-01-01", "to": "2026-01-31"},
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data == dict(
        articles_count=0,
        total_reading_time_seconds=0,
        top_domains=[],
        recent=[],
    )


@pytest.mark.asyncio
async def test_stats_aggregates_and_host_normalization(system) -> None:
    account = await system.account()
    at = datetime(2026, 1, DAY, 10, tzinfo=timezone.utc)
    await seed_visit(system, account, at, "https://example.com/a", 300)
    await seed_visit(system, account, at + timedelta(hours=1), "https://example.com/b", 100)
    await seed_visit(
        system, account, at + timedelta(hours=2), "https://docs.python.org/guide", 50
    )
    response = await system.http.get(
        "/api/v1/reading/history/stats",
        headers=account["headers"],
        params={"from": "2026-01-01", "to": "2026-12-31"},
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["articles_count"] == 3
    assert data["total_reading_time_seconds"] == 450
    assert data["top_domains"][0] == dict(
        domain="example.com", visits=2, reading_time_seconds=400
    )
    assert data["top_domains"][1]["domain"] == "docs.python.org"
    assert [row["page_url"] for row in data["recent"]] == [
        "https://docs.python.org/guide",
        "https://example.com/b",
        "https://example.com/a",
    ]


@pytest.mark.asyncio
async def test_stats_range_validation(system) -> None:
    account = await system.account()
    headers = account["headers"]
    url = "/api/v1/reading/history/stats"
    long_range = await system.http.get(
        url, headers=headers, params={"from": "2025-01-01", "to": "2026-01-03"}
    )
    assert long_range.status_code == 422
    missing = await system.http.get(url, headers=headers, params={"from": "2026-01-01"})
    assert missing.status_code == 422
    reversed_range = await system.http.get(
        url, headers=headers, params={"from": "2026-02-01", "to": "2026-01-01"}
    )
    assert reversed_range.status_code == 422
    # Exactly 366 days is the allowed maximum and must pass.
    full_year = await system.http.get(
        url, headers=headers, params={"from": "2025-01-01", "to": "2026-01-02"}
    )
    assert full_year.status_code == 200


@pytest.mark.asyncio
async def test_stats_reset_after_history_delete(system) -> None:
    account = await system.account()
    await seed_visit(
        system,
        account,
        datetime(2026, 1, DAY, 10, tzinfo=timezone.utc),
        "https://example.com/a",
    )
    cleared = await system.http.delete("/api/v1/reading/history", headers=account["headers"])
    assert cleared.status_code == 204
    response = await system.http.get(
        "/api/v1/reading/history/stats",
        headers=account["headers"],
        params={"from": "2026-01-01", "to": "2026-12-31"},
    )
    assert response.json()["data"]["articles_count"] == 0


# ---------------------------------------------------------------------------
# GET /users/me/reading-insights
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_insights_insufficient_data_never_fabricates_a_signal(system) -> None:
    account = await system.account()
    at = datetime(2026, 1, DAY, 12, tzinfo=timezone.utc)
    await seed_quiz(system, account, at, 1)  # 1 submitted quiz
    await seed_turns(system, account, 1)  # 1 user turn
    response = await system.http.get(
        "/api/v1/users/me/reading-insights",
        headers=account["headers"],
        params={"from": "2026-01-01", "to": "2026-12-31"},
    )
    assert response.status_code == 200
    item = insights_of(response.json())
    assert item["has_sufficient_data"] is False
    assert item["difficulty_signal"] == "none"
    assert item["sample_size"] == 2
    assert item["avg_quiz_score"] == 0.333


@pytest.mark.asyncio
async def test_insights_declining_low_average_marks_high(system) -> None:
    account = await system.account()
    await seed_declining_quizzes(system, account, recent_score=1, questions=3)
    response = await system.http.get(
        "/api/v1/users/me/reading-insights",
        headers=account["headers"],
        params={"from": "2026-01-01", "to": "2026-12-31"},
    )
    item = insights_of(response.json())
    assert item["has_sufficient_data"] is True
    assert item["quiz_trend"] == "declining"
    assert item["avg_quiz_score"] == 0.333
    assert item["difficulty_signal"] == "high"


@pytest.mark.asyncio
async def test_insights_moderate_decline_is_medium(system) -> None:
    account = await system.account()
    # Recent average 0.5 (< 0.6 threshold, >= threshold - 0.15 margin).
    await seed_declining_quizzes(system, account, recent_score=2, questions=4)
    response = await system.http.get(
        "/api/v1/users/me/reading-insights",
        headers=account["headers"],
        params={"from": "2026-01-01", "to": "2026-12-31"},
    )
    item = insights_of(response.json())
    assert item["quiz_trend"] == "declining"
    assert item["difficulty_signal"] == "medium"


@pytest.mark.asyncio
async def test_insights_improving_and_dwell_never_raise(system) -> None:
    account = await system.account()
    at = datetime(2026, 1, DAY, 12, tzinfo=timezone.utc)
    # Five weak quizzes then five strong ones: improving, never difficult.
    base = datetime(2026, 1, 1, 12, tzinfo=timezone.utc)
    for i in range(5):
        await seed_quiz(system, account, base + timedelta(days=i), 1)
    for i in range(5):
        await seed_quiz(system, account, base + timedelta(days=10 + i), 3)
    # High dwell time alone with good quizzes must not raise the signal.
    for i in range(5):
        await seed_visit(system, account, at, "https://example.com/article", 3600)
    response = await system.http.get(
        "/api/v1/users/me/reading-insights",
        headers=account["headers"],
        params={"from": "2026-01-01", "to": "2026-12-31"},
    )
    item = insights_of(response.json())
    assert item["quiz_trend"] == "improving"
    assert item["difficulty_signal"] == "none"


@pytest.mark.asyncio
async def test_insights_range_validation(system) -> None:
    account = await system.account()
    url = "/api/v1/users/me/reading-insights"
    headers = account["headers"]
    long_range = await system.http.get(
        url, headers=headers, params={"from": "2025-01-01", "to": "2026-01-03"}
    )
    assert long_range.status_code == 422
    missing = await system.http.get(url, headers=headers)
    assert missing.status_code == 422


@pytest.mark.asyncio
async def test_insights_reset_after_conversation_and_history_deletes(system) -> None:
    account = await system.account()
    await seed_turns(system, account, 5)
    await seed_visit(
        system,
        account,
        datetime(2026, 1, DAY, 10, tzinfo=timezone.utc),
        "https://example.com/article",
    )
    before = await system.http.get(
        "/api/v1/users/me/reading-insights",
        headers=account["headers"],
        params={"from": "2026-01-01", "to": "2026-12-31"},
    )
    item = insights_of(before.json())
    assert item["sample_size"] == 5  # five user turns, no quizzes
    async with system.db() as db:
        conversation_id = await db.scalar(
            select(Conversation.id).where(
                Conversation.user_id == UUID(account["id"])
            )
        )
    await system.http.delete(
        f"/api/v1/conversations/{conversation_id}", headers=account["headers"]
    )
    await system.http.delete("/api/v1/reading/history", headers=account["headers"])
    after = await system.http.get(
        "/api/v1/users/me/reading-insights",
        headers=account["headers"],
        params={"from": "2026-01-01", "to": "2026-12-31"},
    )
    assert after.json()["data"]["items"] == []
