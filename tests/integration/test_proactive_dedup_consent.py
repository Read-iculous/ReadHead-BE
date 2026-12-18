"""BE-23: proactive dedup TTL cache (ISSUE-043)."""

import pytest
from redis.exceptions import RedisError

from app.core import redis
from tests.integration.provider_wire import ProviderWire

SOURCE = (
    "Reading source material explains how plants convert sunlight into stored "
    "energy. Leaves collect light and water supports the process. The resulting "
    "sugars provide energy for growth and oxygen is released into the air."
)


def proactive_body(paragraph: str = SOURCE, dwell: int = 30) -> dict:
    """One eligible proactive evaluation request."""
    return dict(
        page_url="https://example.com/source",
        paragraph_text=paragraph,
        dwell_time_seconds=dwell,
    )


def dedup_key(user_id: str, paragraph: str = SOURCE) -> str:
    """The exact Redis key the service writes for this user/paragraph pair."""
    from app.services.ai_service import paragraph_fingerprint

    return f"proactive_dedup:{user_id}:{paragraph_fingerprint(paragraph)}"


async def suggest(system, account: dict, body: dict):
    return await system.http.post(
        "/api/v1/ai/proactive-suggest", headers=account["headers"], json=body
    )


@pytest.mark.asyncio
async def test_dedup_cache_hit_generates_one_llm_dispatch(
    system, wire: ProviderWire
) -> None:
    """A repeated paragraph inside 300s never re-dispatches the provider."""
    account = await system.account()
    await system.http.post(
        "/api/v1/api-keys",
        headers=account["headers"],
        json=dict(provider="gemini", api_key="approved-test-gemini-credential"),
    )
    # Key registration pings the provider; only suggestion dispatches count.
    calls = len(wire.calls)
    first = await suggest(system, account, proactive_body())
    assert first.status_code == 200 and first.json()["data"]["has_suggestion"]
    assert len(wire.calls) == calls + 1
    key = dedup_key(account["id"])
    assert await system.cache.ttl(key) > 0 and await system.cache.ttl(key) <= 300
    second = await suggest(system, account, proactive_body())
    assert second.status_code == 200
    assert second.json()["data"] == {"has_suggestion": False}
    assert len(wire.calls) == calls + 1


@pytest.mark.asyncio
async def test_ttl_expiry_and_user_paragraph_isolation(
    system, wire: ProviderWire
) -> None:
    """Expired keys, distinct paragraphs and distinct users dispatch independently."""
    account = await system.account()
    other = await system.account()
    for user in (account, other):
        await system.http.post(
            "/api/v1/api-keys",
            headers=user["headers"],
            json=dict(provider="gemini", api_key="approved-test-gemini-credential"),
        )
    # Two accounts register keys (2 provider pings); count only suggestion deltas.
    calls = len(wire.calls)
    assert (await suggest(system, account, proactive_body())).json()["data"][
        "has_suggestion"
    ]
    await system.cache.delete(dedup_key(account["id"]))
    assert (await suggest(system, account, proactive_body())).json()["data"][
        "has_suggestion"
    ]
    assert len(wire.calls) == calls + 2
    other_paragraph = SOURCE.replace("plants", "fungi")
    assert (await suggest(system, account, proactive_body(other_paragraph))).json()[
        "data"
    ]["has_suggestion"]
    assert len(wire.calls) == calls + 3
    # Another user with the identical paragraph still gets a fresh dispatch.
    assert (await suggest(system, other, proactive_body())).json()["data"][
        "has_suggestion"
    ]
    assert len(wire.calls) == calls + 4


@pytest.mark.asyncio
async def test_upstream_failure_does_not_populate_cache(
    system, wire: ProviderWire
) -> None:
    """Only completed suggestions arm the dedup window."""
    account = await system.account()
    await system.http.post(
        "/api/v1/api-keys",
        headers=account["headers"],
        json=dict(provider="gemini", api_key="approved-test-gemini-credential"),
    )
    calls = len(wire.calls)
    wire.status = 502
    failed = await suggest(system, account, proactive_body())
    assert failed.status_code == 502
    assert not await system.cache.exists(dedup_key(account["id"]))
    wire.status = 200
    recovered = await suggest(system, account, proactive_body())
    assert recovered.status_code == 200 and recovered.json()["data"]["has_suggestion"]
    assert len(wire.calls) == calls + 2


@pytest.mark.asyncio
async def test_degraded_redis_skips_dedup_without_failing(
    system, wire: ProviderWire, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Redis outage degrades silently: no dedup, no error, plain hints work."""
    account = await system.account()
    await system.http.post(
        "/api/v1/api-keys",
        headers=account["headers"],
        json=dict(provider="gemini", api_key="approved-test-gemini-credential"),
    )
    calls = len(wire.calls)

    class FailingCache:
        """Every attribute raises RedisError synchronously at call time, the
        way a dead socket surfaces for both awaited commands and pipelines."""

        def __getattr__(self, name):
            def raise_redis_error(*args, **kwargs):
                raise RedisError("synthetic outage")

            return raise_redis_error

    monkeypatch.setattr(redis, "client", FailingCache())
    for _ in range(2):
        response = await suggest(system, account, proactive_body())
        assert response.status_code == 200
        assert response.json()["data"]["has_suggestion"]
    assert len(wire.calls) == calls + 2
