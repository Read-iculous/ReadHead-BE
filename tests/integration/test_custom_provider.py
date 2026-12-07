"""BE-33: custom OpenAI-compatible provider and the connection-test endpoint.

Exercises the full custom-provider surface against the synthetic wire: storing
a custom key (endpoint + model probe), probe failures that preserve the vault,
streaming through the stored endpoint, and `POST /api-keys/test` for both
draft inputs and stored credentials. Skipped unless
READHEAD_FULL_INTEGRATION=1 with disposable storage URLs.
"""

from uuid import UUID

import pytest
from sqlalchemy import select

from app.core.security import decrypt_secret
from app.models.api_key import UserApiKey
from tests.integration.provider_wire import ProviderWire
from tests.integration.test_ai_quiz_oauth_admin import (
    SOURCE,
    sse_events,
    store_key,
)

CUSTOM_BASE = "https://wire-custom.test/v1"
CUSTOM_KEY = "approved-custom-endpoint-credential"


async def store_custom_key(
    system, account: dict, model: str = "test-model", key: str = CUSTOM_KEY
) -> dict:
    """Store a custom provider key through the real vault + probe pipeline."""
    response = await system.http.post(
        "/api/v1/api-keys",
        headers=account["headers"],
        json=dict(
            provider="custom",
            api_key=key,
            base_url=CUSTOM_BASE,
            model=model,
        ),
    )
    return response


@pytest.mark.asyncio
async def test_custom_key_stores_after_endpoint_and_model_probe(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    response = await store_custom_key(system, account)
    assert response.status_code == 201
    body = response.json()["data"]
    assert body["provider"] == "custom"
    assert body["base_url"] == CUSTOM_BASE
    async with system.db() as db:
        row = await db.scalar(
            select(UserApiKey).where(
                UserApiKey.user_id == UUID(account["id"]),
                UserApiKey.provider == "custom",
            )
        )
        assert row.base_url == CUSTOM_BASE
        assert decrypt_secret(row.encrypted_key) == CUSTOM_KEY
    # Both the key check (GET /models) and the model probe (one-token
    # completion) reached the custom endpoint.
    assert any(call["host"] == "wire-custom.test" for call in wire.calls)
    assert any(
        call["host"] == "wire-custom.test"
        and call["body"]
        and call["body"].get("max_tokens") == 1
        for call in wire.calls
    )


@pytest.mark.asyncio
async def test_custom_key_rejected_when_model_probe_fails(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    wire.status = 404
    wire.error_message = "The model 'missing-model' does not exist"
    try:
        response = await store_custom_key(system, account, model="missing-model")
        # The endpoint is reachable and the key authenticates, so the failure
        # is the model itself: the stream-path mapping surfaces the provider's
        # rejection message rather than the generic key-validation code.
        assert response.status_code == 502
        body = response.json()
        assert body["code"] == "UPSTREAM_AI_ERROR"
        assert "missing-model" in body["detail"]
        async with system.db() as db:
            stored = await db.scalar(
                select(UserApiKey).where(
                    UserApiKey.user_id == UUID(account["id"])
                )
            )
            assert stored is None
    finally:
        wire.status = 200


@pytest.mark.asyncio
async def test_custom_key_rejected_when_endpoint_rejects_key(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    response = await store_custom_key(
        system, account, key="rejected-test-key-credential"
    )
    assert response.status_code == 400
    assert response.json()["code"] == "KEY_VALIDATION_FAILED"
    async with system.db() as db:
        stored = await db.scalar(
            select(UserApiKey).where(UserApiKey.user_id == UUID(account["id"]))
        )
        assert stored is None


@pytest.mark.asyncio
async def test_stream_routes_through_stored_custom_endpoint(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    response = await store_custom_key(system, account)
    assert response.status_code == 201
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, default_provider="custom", default_model="test-model"),
    )
    assert patched.status_code == 200
    stream = await system.http.post(
        "/api/v1/ai/stream",
        headers=account["headers"],
        json=dict(
            task="explain",
            page_url="https://example.com/source",
            page_content=SOURCE,
        ),
    )
    assert stream.status_code == 200
    events = sse_events(stream)
    assert events[0][0] == "start"
    assert [name for name, _ in events][-1] == "done"
    assert any(call["host"] == "wire-custom.test" for call in wire.calls)


@pytest.mark.asyncio
async def test_connection_test_with_draft_inputs(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    response = await system.http.post(
        "/api/v1/api-keys/test",
        headers=account["headers"],
        json=dict(
            provider="custom",
            api_key=CUSTOM_KEY,
            base_url=CUSTOM_BASE,
            model="test-model",
        ),
    )
    assert response.status_code == 200
    body = response.json()["data"]
    assert body["valid"] is True
    assert "test-model" in body["message"]
    async with system.db() as db:
        stored = await db.scalar(
            select(UserApiKey).where(UserApiKey.user_id == UUID(account["id"]))
        )
        assert stored is None


@pytest.mark.asyncio
async def test_connection_test_falls_back_to_stored_credentials(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    await store_custom_key(system, account)
    stored = await system.http.post(
        "/api/v1/api-keys/test",
        headers=account["headers"],
        json=dict(provider="custom"),
    )
    assert stored.status_code == 200
    assert stored.json()["data"]["valid"] is True
    builtin = await system.http.post(
        "/api/v1/api-keys/test",
        headers=account["headers"],
        json=dict(provider="openai"),
    )
    assert builtin.status_code == 200
    assert builtin.json()["data"]["valid"] is True


@pytest.mark.asyncio
async def test_connection_test_without_any_stored_key_is_404(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    response = await system.http.post(
        "/api/v1/api-keys/test",
        headers=account["headers"],
        json=dict(provider="openai"),
    )
    assert response.status_code == 404
    assert response.json()["code"] == "API_KEY_NOT_FOUND"


@pytest.mark.asyncio
async def test_custom_base_url_is_required_in_request(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    response = await system.http.post(
        "/api/v1/api-keys",
        headers=account["headers"],
        json=dict(provider="custom", api_key=CUSTOM_KEY, model="test-model"),
    )
    assert response.status_code == 422
    assert response.json()["code"] == "VALIDATION_ERROR"
