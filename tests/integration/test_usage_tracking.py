"""BE-20 usage aggregation: upsert increments, privacy mode and owner isolation.

Real auth/storage/Redis with synthetic provider frames. `usage_daily` stays
aggregate-only (no message IDs, URLs or content) while Privacy Mode still
records usage, and `GET /users/me/usage` only ever exposes the owner's rows.
"""

from datetime import date, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import func, select

from app.models.conversation import Message
from app.models.usage import UsageDaily
from tests.integration.provider_wire import ProviderWire
from tests.integration.test_ai_quiz_oauth_admin import SOURCE, sse_events, store_key


def payload(provider: str) -> dict:
    return dict(
        task="explain",
        page_url="https://example.com/source",
        page_content=SOURCE,
        provider=provider,
        model="test-model",
    )


async def usage_rows(system: SimpleNamespace, user_id: str) -> list[UsageDaily]:
    async with system.db() as db:
        return list(
            (
                await db.execute(
                    select(UsageDaily)
                    .where(UsageDaily.user_id == UUID(user_id))
                    .order_by(UsageDaily.provider)
                )
            ).scalars()
        )


@pytest.mark.asyncio
async def test_done_event_and_aggregate_increment_together(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    for expected_requests in (1, 2):
        response = await system.http.post(
            "/api/v1/ai/stream", headers=account["headers"], json=payload("openai")
        )
        assert response.status_code == 200
        events = sse_events(response)
        assert events[-1][0] == "done"
        done = events[-1][1]
        assert done["input_tokens"] == 7
        assert done["output_tokens"] == 13
        assert done["total_tokens"] == 20
    rows = await usage_rows(system, account["id"])
    assert len(rows) == 1
    row = rows[0]
    assert row.request_count == 2
    assert row.input_tokens == 14
    assert row.output_tokens == 26
    assert row.date == date.today()
    assert not hasattr(row, "message_id") and not hasattr(row, "page_url")


@pytest.mark.asyncio
async def test_missing_provider_metadata_stores_zeros_with_null_done_fields(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    wire.usage = None
    response = await system.http.post(
        "/api/v1/ai/stream", headers=account["headers"], json=payload("openai")
    )
    events = sse_events(response)
    assert events[-1][0] == "done"
    done = events[-1][1]
    assert done["total_tokens"] is None
    assert done["input_tokens"] is None
    assert done["output_tokens"] is None
    rows = await usage_rows(system, account["id"])
    assert len(rows) == 1
    assert rows[0].request_count == 1
    assert rows[0].input_tokens == 0 and rows[0].output_tokens == 0


@pytest.mark.asyncio
async def test_privacy_mode_still_records_content_free_usage(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    privacy = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json={"version": 1, "privacy_mode_enabled": True},
    )
    assert privacy.status_code == 200
    response = await system.http.post(
        "/api/v1/ai/stream", headers=account["headers"], json=payload("openai")
    )
    events = sse_events(response)
    assert events[-1][0] == "done"
    cid = UUID(events[0][1]["conversation_id"])
    rows = await usage_rows(system, account["id"])
    assert len(rows) == 1 and rows[0].request_count == 1
    async with system.db() as db:
        assert (
            await db.scalar(
                select(func.count())
                .select_from(Message)
                .where(Message.conversation_id == cid)
            )
            == 0
        )


@pytest.mark.asyncio
async def test_usage_endpoint_owner_isolation_and_range_validation(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    owner, stranger = await system.account(), await system.account()
    await store_key(system, owner, "openai")
    streamed = await system.http.post(
        "/api/v1/ai/stream", headers=owner["headers"], json=payload("openai")
    )
    assert streamed.status_code == 200

    mine = await system.http.get("/api/v1/users/me/usage", headers=owner["headers"])
    assert mine.status_code == 200
    body = mine.json()["data"]
    assert body["period"] == "day"
    assert len(body["items"]) == 1
    item = body["items"][0]
    assert item == {
        "date": date.today().isoformat(),
        "provider": "openai",
        "model": "test-model",
        "request_count": 1,
        "input_tokens": 7,
        "output_tokens": 13,
    }

    theirs = await system.http.get(
        "/api/v1/users/me/usage", headers=stranger["headers"]
    )
    assert theirs.status_code == 200
    assert theirs.json()["data"]["items"] == []

    old = (date.today() - timedelta(days=367)).isoformat()
    over = await system.http.get(
        "/api/v1/users/me/usage",
        headers=owner["headers"],
        params={"from": old, "to": date.today().isoformat()},
    )
    assert over.status_code == 422
    assert over.json()["code"] == "VALIDATION_ERROR"

    malformed = await system.http.get(
        "/api/v1/users/me/usage", headers=owner["headers"], params={"from": "tomorrow"}
    )
    assert malformed.status_code == 422


@pytest.mark.asyncio
async def test_failed_stream_before_terminal_frame_adds_no_row(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    wire.status = 500
    response = await system.http.post(
        "/api/v1/ai/stream", headers=account["headers"], json=payload("openai")
    )
    events = sse_events(response)
    assert events[-1][0] == "error"
    assert await usage_rows(system, account["id"]) == []


@pytest.mark.asyncio
async def test_gemini_and_claude_usage_aggregate_separately(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    for provider in ("gemini", "claude"):
        await store_key(system, account, provider)
        response = await system.http.post(
            "/api/v1/ai/stream", headers=account["headers"], json=payload(provider)
        )
        assert response.status_code == 200
        assert sse_events(response)[-1][0] == "done"
    rows = await usage_rows(system, account["id"])
    assert [(row.provider, row.request_count, row.input_tokens, row.output_tokens) for row in rows] == [
        ("claude", 1, 1, 10),
        ("gemini", 1, 7, 13),
    ]


@pytest.mark.asyncio
async def test_trailing_content_after_finish_never_reaches_clients(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    wire.trailing = "LATE-REASONING-DELTA"
    response = await system.http.post(
        "/api/v1/ai/stream", headers=account["headers"], json=payload("openai")
    )
    assert response.status_code == 200
    events = sse_events(response)
    assert events[-1][0] == "done"
    streamed = "".join(data.get("text", "") for name, data in events if name == "token")
    assert "LATE-REASONING-DELTA" not in streamed and "LATE-REASONING-DELTA" not in response.text
