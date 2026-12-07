"""Persona + per-feature assist toggles in settings (BE-35, endpoints §3.4)."""

import pytest

PERSONA_VALUES = ("general", "student", "researcher", "accessibility", "language_learner")


@pytest.mark.asyncio
async def test_settings_defaults_include_persona_and_toggles(
    system, wire  # noqa: ANN001
) -> None:
    account = await system.account()
    response = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["persona"] == "general"
    assert data["dwell_tracking_enabled"] is True
    assert data["gaze_assist_enabled"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("persona", PERSONA_VALUES)
async def test_documented_personas_persist(system, wire, persona: str) -> None:
    account = await system.account()
    current = (
        await system.http.get("/api/v1/users/me/settings", headers=account["headers"])
    ).json()["data"]
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=current["version"], persona=persona),
    )
    assert patched.status_code == 200
    assert patched.json()["data"]["persona"] == persona


@pytest.mark.asyncio
async def test_undocumented_persona_rejected_with_field_error(
    system, wire  # noqa: ANN001
) -> None:
    account = await system.account()
    response = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, persona="wizard"),
    )
    assert (
        response.status_code == 422 and response.json()["code"] == "VALIDATION_ERROR"
    )
    assert response.json()["field"] == "persona"


@pytest.mark.asyncio
async def test_assist_toggles_persist_independently(system, wire) -> None:
    """Each assist feature has its own switch; changing one leaves the others."""
    account = await system.account()
    current = (
        await system.http.get("/api/v1/users/me/settings", headers=account["headers"])
    ).json()["data"]
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(
            version=current["version"],
            dwell_tracking_enabled=False,
            gaze_assist_enabled=True,
        ),
    )
    assert patched.status_code == 200
    data = patched.json()["data"]
    assert data["dwell_tracking_enabled"] is False
    assert data["gaze_assist_enabled"] is True
    assert data["proactive_assistance_enabled"] is current[
        "proactive_assistance_enabled"
    ]
    assert data["persona"] == current["persona"]


@pytest.mark.asyncio
async def test_persona_and_toggles_travel_through_sync(system, wire) -> None:
    """Settings sync shares the PATCH normalization helper (endpoints §3.4)."""
    account = await system.account()
    current = (
        await system.http.get("/api/v1/users/me/settings", headers=account["headers"])
    ).json()["data"]
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(
            version=current["version"],
            persona="researcher",
            dwell_tracking_enabled=False,
        ),
    )
    assert patched.status_code == 200
    pulled = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json=dict(cursor=None)
    )
    assert pulled.status_code == 200
    settings_payload = pulled.json()["data"].get("updated_settings") or {}
    assert settings_payload.get("persona") == "researcher"
    assert settings_payload.get("dwell_tracking_enabled") is False
