"""Full-stack regressions for the 2026-11-29 final-fix batch.

Covers sync `create` mutations (A3), the default-provider reset on key
deletion (A4) and the mid-stream `403 UPSTREAM_KEY_INVALID` mapping (A2).
Skipped unless READHEAD_FULL_INTEGRATION=1 with disposable storage URLs.
"""

from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.models.user_setting import UserSetting
from tests.integration.provider_wire import ProviderWire
from tests.integration.test_ai_quiz_oauth_admin import SOURCE, sse_events, store_key


@pytest.mark.asyncio
async def test_sync_create_mutation_roundtrip_and_duplicate(system) -> None:
    account = await system.account()
    entity_id = str(uuid4())
    created = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="conversation",
                    action="create",
                    entity_id=entity_id,
                    payload=dict(
                        title="Created over sync",
                        page_url="https://example.com/article",
                    ),
                )
            ]
        ),
    )
    assert created.status_code == 200
    record = created.json()["data"]["mutations"][0]["record"]
    assert record["version"] == 1 and record["title"] == "Created over sync"

    duplicate = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="conversation",
                    action="create",
                    entity_id=entity_id,
                    payload=dict(title="Duplicate"),
                )
            ]
        ),
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "SYNC_CONFLICT"
    assert duplicate.json()["server_record"]["id"] == entity_id

    stale = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="conversation",
                    action="update",
                    entity_id=entity_id,
                    payload=dict(title="No base version"),
                )
            ]
        ),
    )
    assert stale.status_code == 400
    assert stale.json()["code"] == "INVALID_SYNC_MUTATION"
    assert stale.json()["field"] == "mutations.0"

    pulled = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json={}
    )
    ids = [row["id"] for row in pulled.json()["data"]["updated_conversations"]]
    assert entity_id in ids


@pytest.mark.asyncio
async def test_deleting_default_provider_key_resets_default_provider(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, default_provider="openai"),
    )
    assert patched.status_code == 200

    deleted = await system.http.delete(
        "/api/v1/api-keys/openai", headers=account["headers"]
    )
    assert deleted.status_code == 204

    settings = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    body = settings.json()["data"]
    assert body["default_provider"] is None
    async with system.db() as db:
        row = await db.scalar(
            select(UserSetting).where(UserSetting.user_id == UUID(account["id"]))
        )
        assert row.default_provider is None

    stream = await system.http.post(
        "/api/v1/ai/stream",
        headers=account["headers"],
        json=dict(
            task="explain",
            page_url="https://example.com/source",
            page_content=SOURCE,
        ),
    )
    assert stream.status_code == 400
    assert stream.json()["code"] == "NO_ACTIVE_API_KEY"


@pytest.mark.asyncio
async def test_mid_stream_provider_auth_rejection_maps_to_upstream_key_invalid(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    wire.status = 401
    response = await system.http.post(
        "/api/v1/ai/stream",
        headers=account["headers"],
        json=dict(
            task="explain",
            page_url="https://example.com/source",
            page_content=SOURCE,
            provider="openai",
            model="test-model",
        ),
    )
    events = sse_events(response)
    assert [name for name, _ in events] == ["start", "error"]
    assert events[-1][1]["code"] == "UPSTREAM_KEY_INVALID"
    async with system.db() as db:
        from sqlalchemy import func

        from app.models.conversation import Message

        count = await db.scalar(
            select(func.count())
            .select_from(Message)
            .where(
                Message.conversation_id == UUID(events[0][1]["conversation_id"]),
                Message.sender_role == "assistant",
            )
        )
        assert count == 0
