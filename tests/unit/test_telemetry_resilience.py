"""Telemetry aggregation survives one poisoned bucket without degrading."""

from types import SimpleNamespace
from uuid import uuid4

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import ResponseError

from app.core.exceptions import AppException
from app.services import admin_service


class _Pipe:
    """Minimal async pipeline stand-in driven by a per-instance result."""

    def __init__(self, outcome) -> None:
        self._outcome = outcome

    async def __aenter__(self) -> "_Pipe":
        return self

    async def __aexit__(self, *args) -> bool:
        return False

    def hgetall(self, key: str) -> None:
        return None

    async def execute(self):
        outcome = self._outcome
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


@pytest.mark.asyncio
async def test_poisoned_bucket_is_skipped_keeps_healthy_aggregate(monkeypatch):
    """A WRONGTYPE bucket must not 503 the whole timeframe — skip and aggregate on."""
    batch = {"n": 0}

    def pipeline(transaction: bool = False) -> _Pipe:
        batch["n"] += 1
        if batch["n"] == 1:
            return _Pipe(ResponseError("WRONGTYPE Operation against a key"))
        return _Pipe(
            [
                {"requests": 5, "errors": 1, "latency_ms": 50, "gemini": 5},
                {"requests": 0},
            ]
        )

    monkeypatch.setattr(
        admin_service.redis, "client", SimpleNamespace(pipeline=pipeline)
    )
    out = await admin_service.telemetry(
        SimpleNamespace(user_id=uuid4(), development=False), "24h"
    )
    # Batch 1 skipped; batches 2 and 3 contributed 5 requests each.
    assert out["data"]["total_requests"] == 10
    assert out["data"]["error_rate"] == pytest.approx(2 / 10)


@pytest.mark.asyncio
async def test_redis_down_still_degrades(monkeypatch):
    """A genuine connection failure keeps the 503 SERVICE_DEGRADED contract."""

    def pipeline(transaction: bool = False) -> _Pipe:
        return _Pipe(RedisConnectionError("connection refused"))

    monkeypatch.setattr(
        admin_service.redis, "client", SimpleNamespace(pipeline=pipeline)
    )
    with pytest.raises(AppException) as error:
        await admin_service.telemetry(
            SimpleNamespace(user_id=uuid4(), development=False), "24h"
        )
    assert error.value.status == 503
    assert error.value.code == "SERVICE_DEGRADED"
