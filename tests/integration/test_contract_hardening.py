"""BE-31: API contract hardening regressions.

Covers sync batch limits (100 mutations / 256 KB, zero-mutation atomicity),
bounded user-row lock waits (`503 SERVICE_DEGRADED` + `Retry-After`), the
model dispatch contract (BE-33: no whitelist; upstream unknown-model errors
surface as `502 UPSTREAM_AI_ERROR`), request size caps
(`page_content`/`page_text`/`dwell_time_seconds`) and the Redis-outage
ephemeral quiz submit behavior. Skipped unless READHEAD_FULL_INTEGRATION=1
with disposable storage URLs.
"""

from uuid import UUID, uuid4

import pytest
from redis.exceptions import RedisError
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import get_settings
from app.core import redis as redis_module
from app.models.conversation import Conversation
from tests.integration.provider_wire import ProviderWire
from tests.integration.test_ai_quiz_oauth_admin import SOURCE, sse_events, store_key

PAGE_CAP = 102400


async def conversation_count(system, account: dict) -> int:
    async with system.db() as db:
        return await db.scalar(
            select(func.count(Conversation.id)).where(
                Conversation.user_id == UUID(account["id"])
            )
        )


def create_batch(count: int, **payload: str) -> dict:
    return dict(
        mutations=[
            dict(
                entity_type="conversation",
                action="create",
                entity_id=str(uuid4()),
                payload=dict(title=f"Batch mutation {index}", **payload),
            )
            for index in range(count)
        ]
    )


@pytest.mark.asyncio
async def test_batch_over_100_mutations_rejected_atomically(system) -> None:
    account = await system.account()
    before = await conversation_count(system, account)
    response = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=create_batch(101),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert await conversation_count(system, account) == before


@pytest.mark.asyncio
async def test_batch_within_limits_succeeds(system) -> None:
    account = await system.account()
    response = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=create_batch(100),
    )
    assert response.status_code == 200
    body = response.json()["data"]
    assert len(body["mutations"]) == 100
    assert all(item["record"]["version"] == 1 for item in body["mutations"])


@pytest.mark.asyncio
async def test_batch_over_256_kb_rejected_atomically(system) -> None:
    account = await system.account()
    before = await conversation_count(system, account)
    # 40 creates x 8 KB page_url (~330 KB JSON) stays under the 100-mutation cap.
    response = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=create_batch(40, page_url="https://example.com/" + "a" * 8100),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
    assert await conversation_count(system, account) == before


@pytest.mark.asyncio
async def test_bad_mutation_rolls_back_the_whole_batch(system) -> None:
    account = await system.account()
    good_id = str(uuid4())
    before = await conversation_count(system, account)
    response = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="conversation",
                    action="create",
                    entity_id=good_id,
                    payload=dict(title="Should never exist"),
                ),
                dict(
                    entity_type="conversation",
                    action="create",
                    entity_id=str(uuid4()),
                    payload=dict(title="Broken", unsupported_field=True),
                ),
            ]
        ),
    )
    assert response.status_code == 400
    assert response.json()["code"] == "INVALID_SYNC_MUTATION"
    assert await conversation_count(system, account) == before
    lookup = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json=dict()
    )
    assert lookup.status_code == 200
    assert lookup.json()["data"]["updated_conversations"] == []


async def hold_user_row_lock(account_id: str):
    """Open a raw connection holding the user row lock without committing."""
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    conn = await engine.connect()
    await conn.execute(
        text("SELECT id FROM users WHERE id = :id FOR UPDATE"), {"id": account_id}
    )
    return engine, conn


@pytest.mark.asyncio
async def test_push_degrades_when_user_row_lock_is_held(system) -> None:
    account = await system.account()
    engine, conn = await hold_user_row_lock(account["id"])
    try:
        response = await system.http.post(
            "/api/v1/sync/push",
            headers=account["headers"],
            json=create_batch(1),
        )
        assert response.status_code == 503
        assert response.json()["code"] == "SERVICE_DEGRADED"
        assert response.headers["retry-after"] == "2"
        await conn.rollback()
    finally:
        await conn.close()
        await engine.dispose()
    released = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=create_batch(1),
    )
    assert released.status_code == 200


@pytest.mark.asyncio
async def test_pull_degrades_when_user_row_lock_is_held(system) -> None:
    account = await system.account()
    engine, conn = await hold_user_row_lock(account["id"])
    try:
        response = await system.http.post(
            "/api/v1/sync/pull", headers=account["headers"], json=dict()
        )
        assert response.status_code == 503
        assert response.json()["code"] == "SERVICE_DEGRADED"
        assert response.headers["retry-after"] == "2"
        await conn.rollback()
    finally:
        await conn.close()
        await engine.dispose()
    released = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json=dict()
    )
    assert released.status_code == 200


@pytest.mark.asyncio
async def test_unknown_model_reaches_upstream_and_surfaces_502(
    system, wire: ProviderWire
) -> None:
    """BE-33: models are not whitelisted; upstream rejections surface as 502."""
    account = await system.account()
    await store_key(system, account, "openai")
    wire.status = 404
    wire.error_message = "The model 'nonexistent-model' does not exist"
    try:
        response = await system.http.post(
            "/api/v1/ai/stream",
            headers=account["headers"],
            json=dict(
                task="explain",
                page_url="https://example.com/source",
                page_content=SOURCE,
                provider="openai",
                model="nonexistent-model",
            ),
        )
        # SSE envelopes keep HTTP 200; the failure rides an `error` event.
        assert response.status_code == 200
        events = sse_events(response)
        assert events[-1][0] == "error"
        error_body = events[-1][1]
        assert error_body["code"] == "UPSTREAM_AI_ERROR"
        assert "nonexistent-model" in error_body["detail"]
        # Dispatched upstream with the model name before rejection.
        assert any(
            call["body"] and call["body"].get("model") == "nonexistent-model"
            for call in wire.calls
        )
    finally:
        wire.status = 200


@pytest.mark.asyncio
async def test_arbitrary_model_dispatches(system, wire: ProviderWire) -> None:
    """BE-33: any model name is dispatched; no whitelist gates the request."""
    account = await system.account()
    await store_key(system, account, "openai")
    response = await system.http.post(
        "/api/v1/ai/stream",
        headers=account["headers"],
        json=dict(
            task="explain",
            page_url="https://example.com/source",
            page_content=SOURCE,
            provider="openai",
            model="gpt-999-synthetic-future",
        ),
    )
    assert response.status_code == 200
    events = sse_events(response)
    assert [name for name, _ in events] == ["start", "token", "token", "citation", "done"]
    assert any(
        call["body"] and call["body"].get("model") == "gpt-999-synthetic-future"
        for call in wire.calls
    )


@pytest.mark.asyncio
async def test_upstream_unknown_model_surfaces_provider_message(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    wire.status = 400
    wire.error_message = 'Model "gpt-4o-mini" does not exist or is deprecated'
    response = await system.http.post(
        "/api/v1/ai/stream",
        headers=account["headers"],
        json=dict(
            task="explain",
            page_url="https://example.com/source",
            page_content=SOURCE,
            provider="openai",
            model="gpt-4o-mini",
        ),
    )
    assert response.status_code == 200  # SSE envelope carries the error event
    events = sse_events(response)
    assert [name for name, _ in events] == ["start", "error"]
    error = events[-1][1]
    assert error["code"] == "UPSTREAM_AI_ERROR"
    assert "does not exist or is deprecated" in error["detail"]
    assert "gpt-4o-mini" in error["detail"]


@pytest.mark.asyncio
async def test_page_content_byte_cap(system) -> None:
    account = await system.account()
    boundary = "é" * (PAGE_CAP // 2)  # exactly 102,400 UTF-8 bytes
    payload = dict(
        task="explain",
        page_url="https://example.com/source",
        page_content=boundary,
        provider="openai",
        model="gpt-4o-mini",
    )
    ok = await system.http.post(
        "/api/v1/ai/stream", headers=account["headers"], json=payload
    )
    assert ok.status_code != 422
    over = await system.http.post(
        "/api/v1/ai/stream",
        headers=account["headers"],
        json={**payload, "page_content": boundary + "é"},
    )
    assert over.status_code == 422
    assert over.json()["code"] == "VALIDATION_ERROR"
    assert over.json()["field"] == "page_content"


@pytest.mark.asyncio
async def test_quiz_page_text_byte_cap(system) -> None:
    account = await system.account()
    over = await system.http.post(
        "/api/v1/quiz/generate",
        headers=account["headers"],
        json=dict(
            page_url="https://example.com/source",
            page_text="é" * (PAGE_CAP // 2 + 1),
        ),
    )
    assert over.status_code == 422
    assert over.json()["code"] == "VALIDATION_ERROR"
    assert over.json()["field"] == "page_text"


@pytest.mark.asyncio
async def test_dwell_time_seconds_cap(system, wire: ProviderWire) -> None:
    account = await system.account()
    over = await system.http.post(
        "/api/v1/ai/proactive-suggest",
        headers=account["headers"],
        json=dict(
            page_url="https://example.com/source",
            paragraph_text=SOURCE[:1000],
            dwell_time_seconds=3601,
        ),
    )
    assert over.status_code == 422
    assert over.json()["code"] == "VALIDATION_ERROR"
    assert over.json()["field"] == "dwell_time_seconds"
    # At the boundary the schema passes; without a stored key the service
    # rejects for a different documented reason (proves the cap was not hit).
    boundary = await system.http.post(
        "/api/v1/ai/proactive-suggest",
        headers=account["headers"],
        json=dict(
            page_url="https://example.com/source",
            paragraph_text=SOURCE[:1000],
            dwell_time_seconds=3600,
        ),
    )
    assert boundary.status_code != 422


class _BrokenRedis:
    """Simulate a full Redis outage at the attribute-access boundary."""

    def __getattr__(self, name: str):
        raise RedisError("synthetic redis outage")


@pytest.mark.asyncio
async def test_ephemeral_quiz_submit_redis_outage_is_service_degraded(
    system, monkeypatch: pytest.MonkeyPatch
) -> None:
    account = await system.account()
    monkeypatch.setattr(redis_module, "client", _BrokenRedis())
    response = await system.http.post(
        f"/api/v1/quiz/{uuid4()}/submit",
        headers=account["headers"],
        json=dict(answers={"0": 1, "1": 2, "2": 3}),
    )
    assert response.status_code == 503
    assert response.json()["code"] == "SERVICE_DEGRADED"


@pytest.mark.asyncio
async def test_ephemeral_quiz_submit_expired_entry_is_not_found(system) -> None:
    account = await system.account()
    response = await system.http.post(
        f"/api/v1/quiz/{uuid4()}/submit",
        headers=account["headers"],
        json=dict(answers={"0": 1, "1": 2, "2": 3}),
    )
    assert response.status_code == 404
    assert response.json()["code"] == "QUIZ_NOT_FOUND"
