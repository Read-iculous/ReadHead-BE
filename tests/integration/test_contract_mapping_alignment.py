"""BE-32: contract mapping alignment regressions.

Covers the cross-session logout `401 REFRESH_TOKEN_MISMATCH`, the settings
`409 SETTINGS_VERSION_CONFLICT` (BE-33 dropped the paired
`INVALID_PROVIDER_MODEL_PAIR` whitelist check — any model syncs through) and
the quiz submit `422 INVALID_ANSWER_SET` split with already-submitted
precedence. Skipped unless READHEAD_FULL_INTEGRATION=1 with disposable
storage URLs.
"""

import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.models.user_setting import UserSetting
from tests.integration.provider_wire import ProviderWire
from tests.integration.test_ai_quiz_oauth_admin import QUIZ, SOURCE, store_key

GOOD_ANSWERS = {"1": 0, "2": 1, "3": 2}


async def configure_openai(system, account: dict) -> None:
    """Point the account's default provider at the mocked OpenAI key."""
    current = await system.http.get("/api/v1/users/me/settings", headers=account["headers"])
    version = current.json()["data"]["version"]
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=version, default_provider="openai"),
    )
    assert patched.status_code == 200, patched.text


async def generate_quiz(system, account: dict) -> str:
    """Generate a 3-question quiz through the mocked provider wire."""
    response = await system.http.post(
        "/api/v1/quiz/generate",
        headers=account["headers"],
        json=dict(page_url="https://example.com/article", page_text=SOURCE),
    )
    assert response.status_code == 200, response.text
    return response.json()["data"]["quiz_id"]


async def submit_quiz(system, account: dict, qid: str, answers: dict):
    return await system.http.post(
        f"/api/v1/quiz/{qid}/submit", headers=account["headers"], json=dict(answers=answers)
    )


@pytest.mark.asyncio
async def test_cross_session_logout_maps_refresh_token_mismatch(system) -> None:
    account = await system.account()
    # A second login of the same user creates a second live session.
    second = await system.http.post(
        "/api/v1/auth/login",
        json=dict(email=account["email"], password=account["password"]),
    )
    assert second.status_code == 200
    other_session = second.json()["data"]

    # Session-A access token + session-B refresh token -> uniform 401.
    cross = await system.http.post(
        "/api/v1/auth/logout",
        headers=account["headers"],
        json=dict(refresh_token=other_session["refresh_token"]),
    )
    assert cross.status_code == 401
    assert cross.json()["code"] == "REFRESH_TOKEN_MISMATCH"
    assert "session" in cross.json()["detail"].lower()

    # A different user's refresh token is the same uniform 401.
    other = await system.account()
    foreign = await system.http.post(
        "/api/v1/auth/logout",
        headers=account["headers"],
        json=dict(refresh_token=other["tokens"]["refresh_token"]),
    )
    assert foreign.status_code == 401
    assert foreign.json()["code"] == "REFRESH_TOKEN_MISMATCH"

    # Undecodable tokens keep the existing TOKEN_INVALID mapping.
    garbage = await system.http.post(
        "/api/v1/auth/logout",
        headers=account["headers"],
        json=dict(refresh_token="not-a-jwt"),
    )
    assert garbage.status_code == 401
    assert garbage.json()["code"] == "TOKEN_INVALID"

    # The other session was never touched; its own logout still works.
    own = await system.http.post(
        "/api/v1/auth/logout",
        headers={"Authorization": "Bearer " + other_session["access_token"]},
        json=dict(refresh_token=other_session["refresh_token"]),
    )
    assert own.status_code == 204


async def settings_row(system, account: dict):
    async with system.db() as db:
        db_row = await db.scalar(
            select(UserSetting).where(UserSetting.user_id == UUID(account["id"]))
        )
        return SimpleNamespace(
            id=str(db_row.id), version=db_row.version, model=db_row.default_model
        )


@pytest.mark.asyncio
async def test_settings_version_conflict_maps_settings_version_conflict(system) -> None:
    account = await system.account()
    stale = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=99, ui_language="en"),
    )
    assert stale.status_code == 409
    body = stale.json()
    assert body["code"] == "SETTINGS_VERSION_CONFLICT"
    assert body["client_version"] == 99
    assert body["server_record"]["version"] >= 1


@pytest.mark.asyncio
async def test_settings_bogus_model_is_accepted_and_persisted(
    system, wire: ProviderWire
) -> None:
    """BE-33: model names are not whitelisted; unknown models surface as 502."""
    account = await system.account()
    before = await settings_row(system, account)
    accepted = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(
            version=before.version,
            default_provider="openai",
            default_model="bogus-model",
        ),
    )
    assert accepted.status_code == 200
    body = accepted.json()
    assert body["data"]["default_model"] == "bogus-model"
    after = await settings_row(system, account)
    assert after.model == "bogus-model"


@pytest.mark.asyncio
async def test_settings_valid_pair_updates_and_provider_switch_resets_model(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    first = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, default_provider="openai", default_model="gpt-4o"),
    )
    assert first.status_code == 200
    assert first.json()["data"]["default_model"] == "gpt-4o"
    # Switching provider without a model resets to that provider's default.
    switched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=2, default_provider="gemini"),
    )
    assert switched.status_code == 200
    assert switched.json()["data"]["default_model"] == "gemini-3.5-flash-lite"


@pytest.mark.asyncio
async def test_sync_push_settings_accept_any_model_and_conflict_preserved(
    system,
) -> None:
    """BE-33: any model syncs through; only the version conflict code remains."""
    account = await system.account()
    current = await settings_row(system, account)
    pair = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="settings",
                    action="update",
                    entity_id=current.id,
                    base_version=current.version,
                    payload=dict(
                        default_provider="openai", default_model="bogus-model"
                    ),
                )
            ]
        ),
    )
    assert pair.status_code == 200
    record = pair.json()["data"]["mutations"][0]["record"]
    assert record["default_model"] == "bogus-model"

    stale = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="settings",
                    action="update",
                    entity_id=current.id,
                    base_version=current.version + 5,
                    payload=dict(ui_language="en"),
                )
            ]
        ),
    )
    assert stale.status_code == 409
    assert stale.json()["code"] == "SYNC_CONFLICT"


@pytest.mark.asyncio
async def test_quiz_invalid_answer_set_maps_distinct_code_and_stays_submittable(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    wire.output = json.dumps(QUIZ)
    await configure_openai(system, account)
    qid = await generate_quiz(system, account)

    missing = await submit_quiz(system, account, qid, {"1": 0, "2": 1})
    assert missing.status_code == 422
    assert missing.json()["code"] == "INVALID_ANSWER_SET"
    assert missing.json()["field"] == "answers"

    extra = await submit_quiz(system, account, qid, {**GOOD_ANSWERS, "4": 0})
    assert extra.status_code == 422
    assert extra.json()["code"] == "INVALID_ANSWER_SET"

    foreign = await submit_quiz(system, account, qid, {"1": 0, "2": 1, "999": 2})
    assert foreign.status_code == 422
    assert foreign.json()["code"] == "INVALID_ANSWER_SET"

    out_of_range = await submit_quiz(system, account, qid, {"1": 4, "2": 1, "3": 2})
    assert out_of_range.status_code == 422
    assert out_of_range.json()["code"] == "VALIDATION_ERROR"

    # The single graded attempt was never consumed by the 422s.
    graded = await submit_quiz(system, account, qid, GOOD_ANSWERS)
    assert graded.status_code == 200
    assert graded.json()["data"]["score"] == 3

    # Already-submitted keeps precedence over answer-set validation.
    retry = await submit_quiz(system, account, qid, {"1": 0, "2": 1})
    assert retry.status_code == 400
    assert retry.json()["code"] == "QUIZ_ALREADY_SUBMITTED"


@pytest.mark.asyncio
async def test_ephemeral_quiz_invalid_answer_set_maps_distinct_code(
    system, wire: ProviderWire
) -> None:
    account = await system.account()
    await store_key(system, account, "openai")
    enabled = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, privacy_mode_enabled=True),
    )
    assert enabled.status_code == 200
    wire.output = json.dumps(QUIZ)
    await configure_openai(system, account)
    qid = await generate_quiz(system, account)

    invalid = await submit_quiz(system, account, qid, {"1": 0})
    assert invalid.status_code == 422
    assert invalid.json()["code"] == "INVALID_ANSWER_SET"
    assert invalid.json()["field"] == "answers"

    graded = await submit_quiz(system, account, qid, GOOD_ANSWERS)
    assert graded.status_code == 200
