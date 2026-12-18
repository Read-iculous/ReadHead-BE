"""Spec v2 settings fields — presentation_mode & auto_quiz_enabled (BE-36).

Covers endpoints §3.4 (PATCH /users/me/settings) and §8.2 (sync push/pull)
for the two FE Spec v2 preferences the extension can no longer keep
device-local once the FE schema rejects unknown fields (FE GAP-08).
"""

import pytest


async def current_settings(system, account) -> dict:
    response = await system.http.get(
        "/api/v1/users/me/settings", headers=account["headers"]
    )
    assert response.status_code == 200
    return response.json()["data"]


@pytest.mark.asyncio
async def test_settings_defaults_include_spec_v2_fields(
    system, wire  # noqa: ANN001
) -> None:
    account = await system.account()
    data = await current_settings(system, account)
    assert data["presentation_mode"] == "bubble"
    assert data["auto_quiz_enabled"] is False
    # FE-13 quiz completion prompt opt-out: default ON (keep the prompt).
    assert data["quiz_prompt_enabled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ("bubble", "side_panel"))
async def test_documented_presentation_modes_persist(
    system, wire, mode: str  # noqa: ANN001
) -> None:
    account = await system.account()
    current = await current_settings(system, account)
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=current["version"], presentation_mode=mode),
    )
    assert patched.status_code == 200
    assert patched.json()["data"]["presentation_mode"] == mode


@pytest.mark.asyncio
async def test_auto_quiz_toggle_persists(system, wire) -> None:
    account = await system.account()
    current = await current_settings(system, account)
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=current["version"], auto_quiz_enabled=True),
    )
    assert patched.status_code == 200
    data = patched.json()["data"]
    assert data["auto_quiz_enabled"] is True
    assert data["version"] == current["version"] + 1


@pytest.mark.asyncio
async def test_quiz_prompt_toggle_persists_and_is_independent(system, wire) -> None:
    """The FE-13 opt-out persists and stays independent of the proactive
    master toggle — turning the prompt off never touches other assists."""
    account = await system.account()
    current = await current_settings(system, account)
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=current["version"], quiz_prompt_enabled=False),
    )
    assert patched.status_code == 200
    data = patched.json()["data"]
    assert data["quiz_prompt_enabled"] is False
    assert data["proactive_assistance_enabled"] is True
    assert data["auto_quiz_enabled"] is False
    assert data["version"] == current["version"] + 1


@pytest.mark.asyncio
async def test_partial_patch_leaves_spec_v2_fields_unchanged(
    system, wire  # noqa: ANN001
) -> None:
    """A PATCH omitting both fields must not change stored values."""
    account = await system.account()
    current = await current_settings(system, account)
    seed = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(
            version=current["version"],
            presentation_mode="side_panel",
            auto_quiz_enabled=True,
        ),
    )
    assert seed.status_code == 200
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=seed.json()["data"]["version"], ui_language="en"),
    )
    assert patched.status_code == 200
    data = patched.json()["data"]
    assert data["presentation_mode"] == "side_panel"
    assert data["auto_quiz_enabled"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ("popup", "BUBBLE", "sidebar", ""))
async def test_undocumented_presentation_mode_rejected_with_field_error(
    system, wire, mode: str  # noqa: ANN001
) -> None:
    account = await system.account()
    current = await current_settings(system, account)
    response = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=current["version"], presentation_mode=mode),
    )
    assert (
        response.status_code == 422 and response.json()["code"] == "VALIDATION_ERROR"
    )
    assert response.json()["field"] == "presentation_mode"
    after = await current_settings(system, account)
    assert after["presentation_mode"] == current["presentation_mode"]
    assert after["version"] == current["version"]


@pytest.mark.asyncio
async def test_explicit_null_rejected(system, wire) -> None:
    account = await system.account()
    response = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, auto_quiz_enabled=None),
    )
    assert (
        response.status_code == 422 and response.json()["code"] == "VALIDATION_ERROR"
    )


@pytest.mark.asyncio
async def test_unknown_field_rejected_for_old_clients(system, wire) -> None:
    """Unknown settings fields stay rejected (FE GAP-08 contract basis)."""
    account = await system.account()
    response = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=1, reading_rhythm_mode="strict"),
    )
    assert (
        response.status_code == 422 and response.json()["code"] == "VALIDATION_ERROR"
    )


@pytest.mark.asyncio
async def test_spec_v2_fields_travel_through_sync(system, wire) -> None:
    """Sync push/pull round-trips both fields (endpoints §8.2)."""
    account = await system.account()
    current = await current_settings(system, account)
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(
            version=current["version"],
            presentation_mode="side_panel",
            auto_quiz_enabled=True,
        ),
    )
    assert patched.status_code == 200
    pulled = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json=dict(cursor=None)
    )
    assert pulled.status_code == 200
    settings_payload = pulled.json()["data"].get("updated_settings") or {}
    assert settings_payload.get("presentation_mode") == "side_panel"
    assert settings_payload.get("auto_quiz_enabled") is True
    assert settings_payload.get("quiz_prompt_enabled") is True

    pushed = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="settings",
                    action="update",
                    entity_id=settings_payload["id"],
                    base_version=settings_payload["version"],
                    payload={
                        "presentation_mode": "bubble",
                        "auto_quiz_enabled": False,
                        "quiz_prompt_enabled": False,
                    },
                )
            ]
        ),
    )
    assert pushed.status_code == 200
    record = pushed.json()["data"]["mutations"][0]["record"]
    assert record["presentation_mode"] == "bubble"
    assert record["auto_quiz_enabled"] is False
    assert record["quiz_prompt_enabled"] is False


@pytest.mark.asyncio
async def test_old_client_sync_push_omitting_fields_keeps_values(
    system, wire  # noqa: ANN001
) -> None:
    """Partial-update semantics: absent fields are never nulled (BE-36)."""
    account = await system.account()
    current = await current_settings(system, account)
    seed = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(
            version=current["version"],
            presentation_mode="side_panel",
            auto_quiz_enabled=True,
        ),
    )
    assert seed.status_code == 200
    stored = seed.json()["data"]

    pushed = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="settings",
                    action="update",
                    entity_id=stored["id"],
                    base_version=stored["version"],
                    payload={"ui_language": "en"},
                )
            ]
        ),
    )
    assert pushed.status_code == 200
    record = pushed.json()["data"]["mutations"][0]["record"]
    assert record["ui_language"] == "en"
    assert record["presentation_mode"] == "side_panel"
    assert record["auto_quiz_enabled"] is True


@pytest.mark.asyncio
async def test_sync_push_unknown_settings_field_rejected(
    system, wire  # noqa: ANN001
) -> None:
    account = await system.account()
    current = await current_settings(system, account)
    pushed = await system.http.post(
        "/api/v1/sync/push",
        headers=account["headers"],
        json=dict(
            mutations=[
                dict(
                    entity_type="settings",
                    action="update",
                    entity_id=current["id"],
                    base_version=current["version"],
                    payload={"presentation_mode": "popup"},
                )
            ]
        ),
    )
    assert pushed.status_code == 400
    assert pushed.json()["code"] == "INVALID_SYNC_MUTATION"
    after = await current_settings(system, account)
    assert after["presentation_mode"] == current["presentation_mode"]


@pytest.mark.asyncio
async def test_ui_theme_patch_persists_and_pull_round_trips(
    system, wire  # noqa: ANN001
) -> None:
    """BE-37 (F16-C2): ui_theme drives portal + extension surface theming."""
    account = await system.account()
    current = await current_settings(system, account)
    patched = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=current["version"], ui_theme="dark"),
    )
    assert patched.status_code == 200
    data = patched.json()["data"]
    assert data["ui_theme"] == "dark"
    assert data["version"] == current["version"] + 1

    pulled = await system.http.post(
        "/api/v1/sync/pull", headers=account["headers"], json=dict(cursor=None)
    )
    assert pulled.status_code == 200
    settings_payload = pulled.json()["data"].get("updated_settings") or {}
    assert settings_payload.get("ui_theme") == "dark"


@pytest.mark.asyncio
@pytest.mark.parametrize("theme", ("purple", "DARK", "system", ""))
async def test_undocumented_ui_theme_rejected_with_field_error(
    system, wire, theme: str  # noqa: ANN001
) -> None:
    account = await system.account()
    current = await current_settings(system, account)
    response = await system.http.patch(
        "/api/v1/users/me/settings",
        headers=account["headers"],
        json=dict(version=current["version"], ui_theme=theme),
    )
    assert (
        response.status_code == 422 and response.json()["code"] == "VALIDATION_ERROR"
    )
    assert response.json()["field"] == "ui_theme"
    after = await current_settings(system, account)
    assert after["ui_theme"] == current["ui_theme"]
