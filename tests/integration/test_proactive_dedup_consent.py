"""BE-23: proactive dedup TTL cache and personalization_consent (ADR-017)."""

import json
from uuid import UUID

import pytest
from redis.exceptions import RedisError
from sqlalchemy import select

from app.core import redis
from app.models.reading_history import ReadingHistory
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


async def settings_version(system, account: dict) -> int:
    response = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    return response.json()["data"]["version"]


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
async def test_consent_default_false_patch_and_sync(system) -> None:
    """New users default to no consent; PATCH persists, versions and syncs."""
    account = await system.account()
    response = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    assert response.status_code == 200
    assert response.json()["data"]["personalization_consent"] is False

    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, personalization_consent=True),
    )
    assert patched.status_code == 200
    assert patched.json()["data"]["personalization_consent"] is True
    assert patched.json()["data"]["version"] == 2

    pulled = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json=dict(cursor=None)
    )
    assert pulled.status_code == 200
    assert pulled.json()["data"]["updated_settings"]["personalization_consent"] is True

    pushed = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="settings",
                    action="update",
                    entity_id=pulled.json()["data"]["updated_settings"]["id"],
                    base_version=2,
                    payload={"personalization_consent": False},
                )
            ]
        ),
    )
    assert pushed.status_code == 200
    assert await settings_version(system, account) == 3


@pytest.mark.asyncio
async def test_consent_revocation_keeps_data_and_is_independent(
    system,
) -> None:
    """Revoking consent deletes nothing and never touches privacy_mode_enabled."""
    account = await system.account()
    history = await system.http.post(
        "/api/v1/reading/history",
        headers=account["headers"],
        json=dict(
            page_url="https://example.com/article",
            page_title="Example Article",
            reading_time_seconds=45,
        ),
    )
    assert history.status_code == 201
    await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, personalization_consent=True),
    )
    await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=2, personalization_consent=False),
    )
    after_revoke = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    data = after_revoke.json()["data"]
    assert data["personalization_consent"] is False
    assert data["privacy_mode_enabled"] is False
    async with system.db() as db:
        rows = await db.scalars(
            select(ReadingHistory).where(
                ReadingHistory.user_id == UUID(account["id"])
            )
        )
        assert len(rows.all()) == 1
    # The two flags are independently mutable in either order.
    await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=3, privacy_mode_enabled=True),
    )
    independent = (await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )).json()["data"]
    assert independent["privacy_mode_enabled"] is True
    assert independent["personalization_consent"] is False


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


@pytest.mark.asyncio
async def test_consent_patch_rejects_null(system) -> None:
    """Settings mutation validation still applies to the new boolean field."""
    account = await system.account()
    response = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, personalization_consent=None),
    )
    assert response.status_code == 422
    assert json.loads(response.text)["code"] == "VALIDATION_ERROR"
    assert await settings_version(system, account) == 1
