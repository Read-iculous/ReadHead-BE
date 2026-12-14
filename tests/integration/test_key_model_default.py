"""F-MODEL-1 (owner report 2026-12-14) — the model typed on a BYOK key used to
be probe-only and silently discarded: `UserApiKey` has no model column, AI
calls always used the seeded `settings.default_model` (gemini-3.5-flash-lite)
and NO portal control could change it. The owner configured "flash 3.1" on the
key and the extension kept showing 3.5.

Contract after the fix: saving an ACTIVE key WITH a model mirrors it into
`settings.default_provider`/`default_model` (same transaction + lock discipline
as key removal). Inactive keys and model-less saves never touch the default.
"""

import pytest
from types import SimpleNamespace

pytestmark = pytest.mark.asyncio

SEEDED_DEFAULT = "gemini-3.5-flash-lite"


async def get_settings(system: SimpleNamespace, account: dict) -> dict:
    response = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    assert response.status_code == 200
    return response.json()["data"]


async def test_active_key_with_model_becomes_the_default(
    system: SimpleNamespace, wire: object
) -> None:
    account = await system.account()
    before = await get_settings(system, account)
    # Seeded account state (user_setting.py): provider=gemini, model=3.5.
    assert before["default_provider"] == "gemini"
    assert before["default_model"] == SEEDED_DEFAULT

    saved = await system.http.post(
        "/api/v1/api-keys",
        headers=account["headers"],
        json=dict(
            provider="gemini",
            api_key="approved-gemini-key",
            model="gemini-3.1-flash-lite-preview",
        ),
    )
    assert saved.status_code == 201

    after = await get_settings(system, account)
    assert after["default_provider"] == "gemini"
    assert after["default_model"] == "gemini-3.1-flash-lite-preview"


async def test_key_without_model_keeps_the_default(
    system: SimpleNamespace, wire: object
) -> None:
    account = await system.account()
    saved = await system.http.post(
        "/api/v1/api-keys",
        headers=account["headers"],
        json=dict(provider="openai", api_key="approved-openai-key"),
    )
    assert saved.status_code == 201

    after = await get_settings(system, account)
    # No model on the key → the seeded default (gemini / 3.5) is untouched.
    assert after["default_provider"] == "gemini"
    assert after["default_model"] == SEEDED_DEFAULT


async def test_inactive_key_never_becomes_the_default(
    system: SimpleNamespace, wire: object
) -> None:
    account = await system.account()
    saved = await system.http.post(
        "/api/v1/api-keys",
        headers=account["headers"],
        json=dict(
            provider="gemini",
            api_key="approved-gemini-key",
            model="gemini-3.1-flash-lite-preview",
            set_active=False,
        ),
    )
    assert saved.status_code == 201

    after = await get_settings(system, account)
    # Inactive key → seeded default (gemini / 3.5) is untouched.
    assert after["default_provider"] == "gemini"
    assert after["default_model"] == SEEDED_DEFAULT


async def test_resaving_with_a_new_model_updates_the_default(
    system: SimpleNamespace, wire: object
) -> None:
    account = await system.account()
    for model in ("gemini-3.1-flash-lite-preview", "gemini-3.5-flash"):
        saved = await system.http.post(
            "/api/v1/api-keys",
            headers=account["headers"],
            json=dict(provider="gemini", api_key="approved-gemini-key", model=model),
        )
        assert saved.status_code == 201
        after = await get_settings(system, account)
        assert after["default_model"] == model
