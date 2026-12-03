"""Language settings and translate validation (BE-21, endpoints §3.3–3.4, §5.2)."""

from types import SimpleNamespace
from uuid import UUID

import pytest
from sqlalchemy import select

from app.models.user_setting import UserSetting
from tests.integration.provider_wire import ProviderWire

SOURCE = "Reading source material explains how plants convert sunlight into stored energy. Leaves collect light and water supports the process. The resulting sugars provide energy for growth and oxygen is released into the air."

TARGET_LANGUAGES = ("vi", "en", "ja", "zh", "ko", "fr", "de", "es")


async def store_key(system: SimpleNamespace, account: dict, provider: str) -> str:
    """Exercise the real key vault against mocked provider authentication HTTP."""
    key = f"approved-test-{provider}-credential"
    response = await system.http.post(
        "/api/v1/api-keys",
        headers=account["headers"],
        json=dict(provider=provider, api_key=key),
    )
    assert response.status_code == 201
    return key


@pytest.mark.asyncio
async def test_unsupported_ui_language_returns_documented_domain_error(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    response = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, ui_language="fr"),
    )
    assert (
        response.status_code == 400
        and response.json()["code"] == "UNSUPPORTED_LANGUAGE"
    )
    assert response.json()["field"] == "ui_language"
    settings = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    assert settings.json()["data"]["ui_language"] == "vi"


@pytest.mark.asyncio
async def test_supported_ui_language_persists_and_travels_through_sync(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, ui_language="en", target_language="ja"),
    )
    assert patched.status_code == 200
    body = patched.json()["data"]
    assert body["ui_language"] == "en" and body["target_language"] == "ja"
    async with system.db() as db:
        row = await db.scalar(
            select(UserSetting).where(UserSetting.user_id == UUID(account["id"]))
        )
        assert row.ui_language == "en" and row.target_language == "ja"
    pulled = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json={}
    )
    settings = pulled.json()["data"]["updated_settings"]
    assert settings["ui_language"] == "en" and settings["target_language"] == "ja"


@pytest.mark.asyncio
async def test_unsupported_target_language_rejected_in_settings_and_stream(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    baseline = len(wire.calls)
    response = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, target_language="xx"),
    )
    assert (
        response.status_code == 400
        and response.json()["code"] == "UNSUPPORTED_LANGUAGE"
    )
    assert response.json()["field"] == "target_language"
    stream = await system.http.post(
        "/api/v1/ai/stream",
        headers=account["headers"],
        json=dict(
            task="translate",
            page_url="https://example.com/source",
            page_content=SOURCE,
            target_language="xx",
        ),
    )
    assert stream.status_code == 400 and stream.json()["code"] == "UNSUPPORTED_LANGUAGE"
    assert stream.json()["field"] == "target_language"
    assert len(wire.calls) == baseline


@pytest.mark.asyncio
async def test_supported_target_languages_accepted_everywhere(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    for index, language in enumerate(TARGET_LANGUAGES):
        response = await system.http.patch(
            "/api/v1/users/me/settings",
            headers=account["headers"],
            json=dict(version=index + 1, target_language=language),
        )
        assert response.status_code == 200, language
        assert response.json()["data"]["target_language"] == language


@pytest.mark.asyncio
async def test_sync_push_rejects_invalid_language_as_sync_mutation(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    settings = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    settings_id = settings.json()["data"]["id"]
    pushed = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="settings",
                    action="update",
                    entity_id=settings_id,
                    base_version=1,
                    payload=dict(ui_language="fr"),
                )
            ]
        ),
    )
    assert pushed.status_code == 400
    assert pushed.json()["code"] == "INVALID_SYNC_MUTATION"


@pytest.mark.asyncio
async def test_stream_target_language_overrides_without_persisting(
    system: SimpleNamespace, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    stream = await system.http.post(
        "/api/v1/ai/stream",
        headers=account["headers"],
        json=dict(
            task="translate",
            page_url="https://example.com/source",
            page_content=SOURCE,
            target_language="ja",
            provider="openai",
            model="test-model",
        ),
    )
    assert stream.status_code == 200, stream.text[:300]
    assert "start" in stream.text and "done" in stream.text
    settings = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    body = settings.json()["data"]
    assert body["target_language"] == "vi" and body["version"] == 1
