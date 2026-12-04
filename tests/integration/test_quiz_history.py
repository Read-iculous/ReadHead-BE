"""Quiz history, stats and detail review (BE-22, endpoints §6.3-6.5)."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.core import middleware
from app.core.config import get_settings
from app.models.quiz import QuizRecord
from tests.integration.test_ai_quiz_oauth_admin import QUIZ, SOURCE, store_key

QUESTIONS = QUIZ["questions"]
ALL_CORRECT = {str(q["question_id"]): q["correct_option"] for q in QUESTIONS}


def wrong_answers(correct: int) -> dict:
    """Answer exactly `correct` questions right out of three."""
    answers = {}
    for index, question in enumerate(QUESTIONS):
        answers[str(question["question_id"])] = (
            question["correct_option"]
            if index < correct
            else (question["correct_option"] + 1) % 4
        )
    return answers


async def seed_quiz(
    system: SimpleNamespace,
    account: dict,
    created_at: datetime | None = None,
    score: int | None = None,
    page_url: str = "https://example.com/source",
    page_title: str | None = None,
) -> UUID:
    """Insert a persistent quiz row directly for bounded history setup."""
    async with system.db() as db:
        row = QuizRecord(
            id=uuid4(),
            user_id=UUID(account["id"]),
            page_url=page_url,
            page_title=page_title,
            questions_payload=QUESTIONS,
            score=score,
            user_answers=ALL_CORRECT if score is not None else None,
            submitted_at=(
                created_at or datetime.now(timezone.utc) if score is not None else None
            ),
        )
        if created_at is not None:
            row.created_at = created_at
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row.id


@pytest.mark.asyncio
async def test_empty_history_is_not_an_error(system: SimpleNamespace, wire) -> None:
    account = await system.account()
    response = await system.http.get("/api/v1/quiz", headers=account["headers"])
    assert response.status_code == 200
    body = response.json()["data"]
    assert body["items"] == [] and body["total"] == 0


@pytest.mark.asyncio
async def test_history_flags_scores_and_titles(system: SimpleNamespace, wire) -> None:
    account = await system.account()
    submitted = await seed_quiz(system, account, score=3, page_title="Seeded")
    unsubmitted = await seed_quiz(system, account)
    response = await system.http.get("/api/v1/quiz", headers=account["headers"])
    body = response.json()["data"]
    assert body["total"] == 2 and body["page_size"] == 50
    by_id = {str(item["id"]): item for item in body["items"]}
    done = by_id[str(submitted)]
    todo = by_id[str(unsubmitted)]
    assert (
        done["is_submitted"]
        and done["score"] == 3
        and done["submitted_at"] is not None
        and done["page_title"] == "Seeded"
        and done["total_questions"] == 3
    )
    assert (
        not todo["is_submitted"]
        and todo["score"] is None
        and todo["submitted_at"] is None
        and todo["page_title"] is None
    )


@pytest.mark.asyncio
async def test_status_filter(system: SimpleNamespace, wire) -> None:
    account = await system.account()
    await seed_quiz(system, account, score=3)
    await seed_quiz(system, account)
    await seed_quiz(system, account)
    submitted = await system.http.get(
        "/api/v1/quiz", headers=account["headers"], params={"status": "submitted"}
    )
    unsubmitted = await system.http.get(
        "/api/v1/quiz", headers=account["headers"], params={"status": "unsubmitted"}
    )
    everything = await system.http.get("/api/v1/quiz", headers=account["headers"])
    assert submitted.json()["data"]["total"] == 1
    assert unsubmitted.json()["data"]["total"] == 2
    assert everything.json()["data"]["total"] == 3


@pytest.mark.asyncio
async def test_utc_date_boundaries_are_inclusive(system: SimpleNamespace, wire) -> None:
    account = await system.account()
    await seed_quiz(
        system,
        account,
        created_at=datetime(2026, 12, 1, 23, 59, 59, tzinfo=timezone.utc),
        score=3,
    )
    await seed_quiz(
        system,
        account,
        created_at=datetime(2026, 12, 2, 0, 0, 1, tzinfo=timezone.utc),
        score=3,
    )
    response = await system.http.get(
        "/api/v1/quiz",
        headers=account["headers"],
        params={"from": "2026-12-01", "to": "2026-12-01"},
    )
    body = response.json()["data"]
    assert body["total"] == 1
    assert body["items"][0]["created_at"].startswith("2026-12-01T23:59")


@pytest.mark.asyncio
async def test_range_over_366_days_rejected(system: SimpleNamespace, wire) -> None:
    account = await system.account()
    for path in ("/api/v1/quiz", "/api/v1/quiz/stats"):
        response = await system.http.get(
            path,
            headers=account["headers"],
            params={"from": "2025-01-01", "to": "2026-12-01"},
        )
        assert (
            response.status_code == 422
            and response.json()["code"] == "VALIDATION_ERROR"
        )
    missing = await system.http.get("/api/v1/quiz/stats", headers=account["headers"])
    assert missing.status_code == 422


@pytest.mark.asyncio
async def test_domain_filter(system: SimpleNamespace, wire) -> None:
    account = await system.account()
    await seed_quiz(system, account, score=3, page_url="https://example.com/a")
    await seed_quiz(system, account, score=3, page_url="https://other.org/b")
    response = await system.http.get(
        "/api/v1/quiz",
        headers=account["headers"],
        params={"domain": "example.com"},
    )
    body = response.json()["data"]
    assert body["total"] == 1
    assert body["items"][0]["page_url"] == "https://example.com/a"


@pytest.mark.asyncio
async def test_pagination_and_default_page_size(system: SimpleNamespace, wire) -> None:
    account = await system.account()
    for _ in range(12):
        await seed_quiz(system, account, score=3)
    default = await system.http.get("/api/v1/quiz", headers=account["headers"])
    assert default.json()["data"]["page_size"] == 50
    page_two = await system.http.get(
        "/api/v1/quiz",
        headers=account["headers"],
        params={"page": 2, "page_size": 10},
    )
    body = page_two.json()["data"]
    assert body["total"] == 12 and body["page"] == 2 and len(body["items"]) == 2
    beyond = await system.http.get(
        "/api/v1/quiz",
        headers=account["headers"],
        params={"page": 9, "page_size": 10},
    )
    assert beyond.status_code == 200 and beyond.json()["data"]["items"] == []


@pytest.mark.asyncio
async def test_stats_counts_only_submitted_with_rounded_average(
    system: SimpleNamespace, wire
) -> None:
    account = await system.account()
    await seed_quiz(system, account, score=3)
    await seed_quiz(system, account, score=2)
    await seed_quiz(system, account, score=1)
    await seed_quiz(system, account, score=None)
    today = datetime.now(timezone.utc).date()
    response = await system.http.get(
        "/api/v1/quiz/stats",
        headers=account["headers"],
        params={"from": today.isoformat(), "to": today.isoformat()},
    )
    body = response.json()["data"]
    assert len(body["days"]) == 1
    day = body["days"][0]
    assert day["attempts"] == 3 and day["avg_score"] == 0.667
    assert body["overall"] == {"total_submitted": 3, "avg_score": 0.667}


@pytest.mark.asyncio
async def test_submitted_detail_carries_review(system: SimpleNamespace, wire) -> None:
    account = await system.account()
    qid = await seed_quiz(system, account, score=3)
    response = await system.http.get(f"/api/v1/quiz/{qid}", headers=account["headers"])
    body = response.json()["data"]
    assert body["is_submitted"] and body["total"] == 3 and body["score"] == 3
    assert all(
        "selected_option" in q
        and "correct_option" in q
        and "explanation" in q
        and q["is_correct"]
        for q in body["questions"]
    )


@pytest.mark.asyncio
async def test_unsubmitted_detail_hides_answers(system: SimpleNamespace, wire) -> None:
    account = await system.account()
    qid = await seed_quiz(system, account)
    response = await system.http.get(f"/api/v1/quiz/{qid}", headers=account["headers"])
    body = response.json()["data"]
    assert body["is_submitted"] is False and body["score"] is None
    assert all(
        "selected_option" not in q
        and "correct_option" not in q
        and "explanation" not in q
        for q in body["questions"]
    )


@pytest.mark.asyncio
async def test_foreign_quiz_is_not_found(system: SimpleNamespace, wire) -> None:
    account, stranger = await system.account(), await system.account()
    qid = await seed_quiz(system, account, score=3)
    response = await system.http.get(f"/api/v1/quiz/{qid}", headers=stranger["headers"])
    assert response.status_code == 404 and response.json()["code"] == "QUIZ_NOT_FOUND"


@pytest.mark.asyncio
async def test_private_quizzes_never_surface_and_expiry_is_404(
    system: SimpleNamespace, wire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    assert (
        await system.http.patch(
            "/api/v1/users/me/settings",
            headers=account["headers"],
            json=dict(version=1, default_provider="openai", privacy_mode_enabled=True),
        )
    ).status_code == 200
    wire.output = json.dumps(QUIZ)
    generated = await system.http.post(
        "/api/v1/quiz/generate",
        headers=account["headers"],
        json=dict(
            page_url="https://example.com/source",
            page_title="Private page",
            page_text=SOURCE,
        ),
    )
    assert generated.status_code == 200
    qid = generated.json()["data"]["quiz_id"]
    listed = await system.http.get("/api/v1/quiz", headers=account["headers"])
    assert listed.json()["data"]["items"] == []
    detail = await system.http.get(f"/api/v1/quiz/{qid}", headers=account["headers"])
    assert detail.status_code == 404 and detail.json()["code"] == "QUIZ_NOT_FOUND"
    await system.cache.delete(f"ephemeral_quiz:{qid}")
    expired = await system.http.get(f"/api/v1/quiz/{qid}", headers=account["headers"])
    assert expired.status_code == 404


@pytest.mark.asyncio
async def test_submitted_quiz_stays_non_retryable(
    system: SimpleNamespace, wire
) -> None:
    account = await system.account()
    qid = await seed_quiz(system, account, score=3)
    retry = await system.http.post(
        f"/api/v1/quiz/{qid}/submit",
        headers=account["headers"],
        json={"answers": ALL_CORRECT},
    )
    assert retry.status_code == 400 and retry.json()["code"] == "QUIZ_ALREADY_SUBMITTED"


@pytest.mark.asyncio
async def test_quiz_reads_use_general_bucket_not_ai(
    system: SimpleNamespace, wire, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = await system.account()
    # Pin the AI bucket to 30 regardless of runner env so the 31st request
    # deterministically trips 429 while quiz reads stay on the general bucket.
    cfg = get_settings().model_copy(update=dict(ai_requests_per_minute=30))
    monkeypatch.setattr(middleware, "get_settings", lambda: cfg)
    # Exhaust the AI bucket (30/min) with rejected generation attempts.
    codes = set()
    for _ in range(31):
        response = await system.http.post(
            "/api/v1/quiz/generate", headers=account["headers"], json={}
        )
        codes.add(response.status_code)
    assert 429 in codes
    fresh = await system.http.get("/api/v1/quiz", headers=account["headers"])
    assert fresh.status_code == 200


@pytest.mark.asyncio
async def test_generation_stamps_page_title_and_submit_stamps_submitted_at(
    system: SimpleNamespace, wire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    assert (
        await system.http.patch(
            "/api/v1/users/me/settings",
            headers=account["headers"],
            json=dict(version=1, default_provider="openai", default_model="test-model"),
        )
    ).status_code == 200
    wire.output = json.dumps(QUIZ)
    generated = await system.http.post(
        "/api/v1/quiz/generate",
        headers=account["headers"],
        json=dict(
            page_url="https://example.com/source",
            page_title="Live article",
            page_text=SOURCE,
        ),
    )
    qid = generated.json()["data"]["quiz_id"]
    async with system.db() as db:
        row = await db.get(QuizRecord, UUID(qid))
        assert row.page_title == "Live article" and row.submitted_at is None
    submitted = await system.http.post(
        f"/api/v1/quiz/{qid}/submit",
        headers=account["headers"],
        json={"answers": ALL_CORRECT},
    )
    assert submitted.status_code == 200 and submitted.json()["data"]["score"] == 3
    async with system.db() as db:
        row = await db.get(QuizRecord, UUID(qid))
        assert row.submitted_at is not None
