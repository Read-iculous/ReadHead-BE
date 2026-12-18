"""Final-fix batch (2026-11-29): SSE heartbeat, mid-stream key mapping,
sync `create` mutations, default-provider reset and stream Retry-After."""

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.core import redis
from app.core.ai.base import BaseAIProvider
from app.core.ai.cleanup import shielded_cleanup
from app.core.ai.errors import provider_error
from app.core.auth import Principal
from app.core.exceptions import AppException
from app.schemas.sync import SyncMutation, SyncPushRequest
from app.services import ai_service, api_key_service, sync_service

# ---------------------------------------------------------------------------
# A2 — provider auth-error mapping by phase
# ---------------------------------------------------------------------------


def auth_failure(status: int) -> httpx.HTTPStatusError:
    response = httpx.Response(status, request=httpx.Request("GET", "https://x"))
    return httpx.HTTPStatusError("", request=response.request, response=response)


@pytest.mark.parametrize("status", [401, 403])
def test_validate_flow_auth_failure_keeps_key_validation_failed(status: int) -> None:
    error = provider_error(auth_failure(status))
    assert (error.status, error.code) == (400, "KEY_VALIDATION_FAILED")


@pytest.mark.parametrize("status", [401, 403])
def test_mid_stream_auth_failure_maps_to_upstream_key_invalid(status: int) -> None:
    error = provider_error(auth_failure(status), midstream=True)
    assert (error.status, error.code) == (403, "UPSTREAM_KEY_INVALID")


class BurstThenAuthFailureProvider(BaseAIProvider):
    """Stream one token, then let the provider reject the key mid-stream."""

    def __init__(self) -> None:
        super().__init__("mock-key")

    async def generate_stream(self, messages, model):
        try:
            yield "hello"
            raise auth_failure(401)
        finally:
            await shielded_cleanup(self._closed)

    async def _closed(self) -> None:
        pass

    async def validate_key(self) -> bool:
        return True


async def collect_events(monkeypatch: pytest.MonkeyPatch, provider) -> list[str]:
    monkeypatch.setattr(ai_service.redis, "metric", AsyncMock())
    monkeypatch.setattr(ai_service.redis.client, "exists", AsyncMock(return_value=0))
    monkeypatch.setattr(ai_service, "persist", AsyncMock())
    events = []
    principal = Principal(uuid4(), uuid4(), "user")
    prepared = ai_service.PreparedStream(
        uuid4(),
        uuid4(),
        False,
        "openai",
        "test-model",
        provider,
        [{"role": "user", "content": "source"}],
        {"p-1": "source"},
        SimpleNamespace(close=AsyncMock()),
    )
    async for event in ai_service.generate(principal, prepared):
        events.append(event)
    return events


@pytest.mark.asyncio
async def test_mid_stream_auth_error_event_uses_upstream_key_invalid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = await collect_events(monkeypatch, BurstThenAuthFailureProvider())
    names = [event.split("\n")[0].removeprefix("event: ") for event in events]
    assert names[-1] == "error"
    assert "done" not in names
    assert '"code": "UPSTREAM_KEY_INVALID"' in events[-1]


# ---------------------------------------------------------------------------
# A1 — 8s SSE heartbeat while the provider is silent
# ---------------------------------------------------------------------------


class SilentThenTokenProvider(BaseAIProvider):
    """Yield one token, stall, then finish so heartbeats must bridge the gap."""

    def __init__(self, stall: float) -> None:
        super().__init__("mock-key")
        self._stall = stall
        self.finish_reason = "stop"

    async def generate_stream(self, messages, model):
        try:
            yield "hello"
            await asyncio.sleep(self._stall)
            yield "world"
        finally:
            await shielded_cleanup(self._closed)

    async def _closed(self) -> None:
        pass

    async def validate_key(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_heartbeat_comment_bridges_silent_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ai_service, "HEARTBEAT_INTERVAL", 0.04)
    monkeypatch.setattr(ai_service, "STREAM_STALL_BASE", 5.0)
    events = await collect_events(monkeypatch, SilentThenTokenProvider(stall=0.12))
    heartbeats = [event for event in events if event == ai_service.HEARTBEAT_FRAME]
    assert heartbeats, "No heartbeat comment was emitted during the stall"
    first = events.index(ai_service.HEARTBEAT_FRAME)
    assert "event: token" in events[first - 1]
    assert "event: token" in "".join(events[first + 1 :])
    # Heartbeats are SSE comments: no event name, so parsers ignore them.
    assert all(not frame.startswith("event:") for frame in heartbeats)


@pytest.mark.asyncio
async def test_no_heartbeat_when_tokens_flow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events = await collect_events(monkeypatch, SilentThenTokenProvider(stall=0))
    assert ai_service.HEARTBEAT_FRAME not in events
    assert events[-1].startswith("event: done")


@pytest.mark.asyncio
async def test_stalled_provider_still_times_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ai_service, "HEARTBEAT_INTERVAL", 0.02)
    monkeypatch.setattr(ai_service, "STREAM_STALL_BASE", 0.05)
    monkeypatch.setattr(ai_service, "STREAM_STALL_CAP", 0.05)

    class StalledProvider(SilentThenTokenProvider):
        async def generate_stream(self, messages, model):
            try:
                yield "hello"
                await asyncio.sleep(5)
            finally:
                await shielded_cleanup(self._closed)

    events = await collect_events(monkeypatch, StalledProvider(stall=5))
    assert events[-1].startswith("event: error")
    assert '"code": "UPSTREAM_AI_TIMEOUT"' in events[-1]
    assert ai_service.HEARTBEAT_FRAME in events


# ---------------------------------------------------------------------------
# A3 — sync `create` mutation
# ---------------------------------------------------------------------------


def test_create_mutation_allows_missing_base_version() -> None:
    mutation = SyncMutation(
        entity_type="conversation",
        action="create",
        entity_id=uuid4(),
        payload={"title": "Synced"},
    )
    assert mutation.base_version is None


def test_create_mutation_rejects_base_version() -> None:
    with pytest.raises(ValidationError):
        SyncMutation(
            entity_type="conversation",
            action="create",
            entity_id=uuid4(),
            base_version=1,
        )


@pytest.mark.parametrize("action", ["update", "delete"])
def test_update_and_delete_still_require_base_version(action: str) -> None:
    with pytest.raises(ValidationError):
        SyncMutation(entity_type="conversation", action=action, entity_id=uuid4())
    ok = SyncMutation(
        entity_type="conversation", action=action, entity_id=uuid4(), base_version=2
    )
    assert ok.base_version == 2


def principal() -> Principal:
    return Principal(uuid4(), uuid4(), "user")


def fake_push_db(monkeypatch: pytest.MonkeyPatch, existing) -> MagicMock:
    """Mock the transaction with a controllable row lookup."""
    added = []
    db = MagicMock()
    db.add = MagicMock(side_effect=added.append)
    db.scalar = AsyncMock(return_value=existing)
    # BE-31: push/pull open a bounded transaction that first sets
    # `SET LOCAL lock_timeout`; stub the statement out.
    db.execute = AsyncMock()

    async def flush() -> None:
        for row in added:
            row.is_deleted = False

    db.flush = flush

    @asynccontextmanager
    async def fake_transaction():
        yield db

    monkeypatch.setattr(sync_service, "bounded_transaction", fake_transaction)
    monkeypatch.setattr(
        sync_service,
        "sync_stamp",
        AsyncMock(return_value=datetime.now(timezone.utc)),
    )
    return db


@pytest.mark.asyncio
async def test_sync_push_create_inserts_with_server_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_push_db(monkeypatch, existing=None)
    result = await sync_service.push(
        principal(),
        SyncPushRequest(
            mutations=[
                dict(
                    entity_type="conversation",
                    action="create",
                    entity_id=str(uuid4()),
                    payload=dict(
                        title="Synced conversation",
                        page_url="https://example.com/article",
                    ),
                )
            ]
        ),
    )
    record = result["data"]["mutations"][0]
    assert record["entity_type"] == "conversation"
    assert record["record"]["version"] == 1
    assert record["record"]["title"] == "Synced conversation"
    assert record["record"]["page_url"] == "https://example.com/article"


@pytest.mark.asyncio
@pytest.mark.parametrize("tombstoned", [False, True])
async def test_sync_push_duplicate_create_conflicts(
    monkeypatch: pytest.MonkeyPatch, tombstoned: bool
) -> None:
    existing = SimpleNamespace(
        id=uuid4(),
        user_id=uuid4(),
        title="Already there",
        page_url="https://example.com/article",
        page_title=None,
        reading_session_id=None,
        version=3,
        is_deleted=tombstoned,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    fake_push_db(monkeypatch, existing=existing)
    with pytest.raises(AppException) as failure:
        await sync_service.push(
            principal(),
            SyncPushRequest(
                mutations=[
                    dict(
                        entity_type="conversation",
                        action="create",
                        entity_id=str(existing.id),
                        payload=dict(title="Duplicate"),
                    )
                ]
            ),
        )
    assert (failure.value.status, failure.value.code) == (409, "SYNC_CONFLICT")
    assert failure.value.extra["server_record"]["id"] == existing.id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entity_type", "payload"),
    [
        ("conversation", dict(title="Broken", unsupported_field=1)),
        ("settings", dict(default_provider="openai")),
        ("conversation", {}),  # missing required title
    ],
)
async def test_sync_push_invalid_create_payload_is_rejected(
    monkeypatch: pytest.MonkeyPatch, entity_type: str, payload: dict
) -> None:
    fake_push_db(monkeypatch, existing=None)
    with pytest.raises(AppException) as failure:
        await sync_service.push(
            principal(),
            SyncPushRequest(
                mutations=[
                    dict(
                        entity_type=entity_type,
                        action="create",
                        entity_id=str(uuid4()),
                        payload=payload,
                    )
                ]
            ),
        )
    assert (failure.value.status, failure.value.code) == (
        400,
        "INVALID_SYNC_MUTATION",
    )


# ---------------------------------------------------------------------------
# A4 — deleting the default provider's key resets default_provider
# ---------------------------------------------------------------------------


class FakeMutex:
    def __init__(self, key: str) -> None:
        pass

    async def acquire(self, wait: float = 2, ttl: int = 5) -> bool:
        return True

    async def release(self) -> None:
        pass


def fake_remove_db(monkeypatch: pytest.MonkeyPatch, deleted: bool, settings):
    db = MagicMock()
    db.execute = AsyncMock(
        return_value=SimpleNamespace(
            scalar_one_or_none=lambda: uuid4() if deleted else None
        )
    )

    @asynccontextmanager
    async def fake_transaction():
        yield db

    monkeypatch.setattr(api_key_service, "transaction", fake_transaction)
    monkeypatch.setattr(api_key_service.redis, "Mutex", FakeMutex)
    monkeypatch.setattr(
        api_key_service, "settings_for", AsyncMock(return_value=settings)
    )
    stamp = AsyncMock(return_value=datetime.now(timezone.utc))
    monkeypatch.setattr(api_key_service, "sync_stamp", stamp)
    return stamp


@pytest.mark.asyncio
async def test_remove_resets_matching_default_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(default_provider="openai", version=4)
    stamp = fake_remove_db(monkeypatch, deleted=True, settings=settings)
    await api_key_service.remove(principal(), "openai")
    assert settings.default_provider is None
    assert settings.version == 5
    assert settings.updated_at == stamp.return_value
    stamp.assert_awaited_once()


@pytest.mark.asyncio
async def test_remove_keeps_other_default_providers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(default_provider="gemini", version=4)
    stamp = fake_remove_db(monkeypatch, deleted=True, settings=settings)
    await api_key_service.remove(principal(), "openai")
    assert settings.default_provider == "gemini"
    assert settings.version == 4
    stamp.assert_not_awaited()


@pytest.mark.asyncio
async def test_remove_unknown_key_raises_404(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(default_provider="openai", version=4)
    fake_remove_db(monkeypatch, deleted=False, settings=settings)
    with pytest.raises(AppException) as failure:
        await api_key_service.remove(principal(), "openai")
    assert (failure.value.status, failure.value.code) == (404, "API_KEY_NOT_FOUND")


# ---------------------------------------------------------------------------
# A5 — Retry-After on 429 STREAM_CONCURRENCY_EXCEEDED
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "status", "code"),
    [(1, 429, "STREAM_CONCURRENCY_EXCEEDED"), (2, 409, "CONVERSATION_BUSY")],
)
async def test_stream_lease_rejection_headers(
    monkeypatch: pytest.MonkeyPatch, result: int, status: int, code: str
) -> None:
    monkeypatch.setattr(redis.client, "eval", AsyncMock(return_value=result))
    lease = redis.StreamLease(str(uuid4()), str(uuid4()))
    with pytest.raises(AppException) as failure:
        await lease.acquire()
    assert (failure.value.status, failure.value.code) == (status, code)
    if status == 429:
        assert failure.value.headers == {"Retry-After": "30"}
    else:
        assert "Retry-After" not in failure.value.headers
