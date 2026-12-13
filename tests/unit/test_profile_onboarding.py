"""Named onboarding remains isolated, idempotent and development-only."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from app.core import middleware
from app.core.exceptions import AppException
from app.models.user_setting import UserSetting
from app.routers import profiles
from app.schemas.profile import ProfileCreate
from app.services import profile_service


def profile(data: ProfileCreate, **values) -> SimpleNamespace:
    return SimpleNamespace(
        **dict(
            id=data.profile_id,
            full_name=data.full_name,
            email=f"profile-{data.profile_id.hex}@profiles.readhead.invalid",
            role="user",
            status="active",
            is_active=True,
            is_verified=False,
            avatar_url=None,
            created_at=datetime.now(timezone.utc),
        )
        | values
    )


def use_database(monkeypatch, db):
    @asynccontextmanager
    async def transaction():
        yield db

    monkeypatch.setattr(profile_service, "transaction", transaction)
    monkeypatch.setattr(
        profile_service,
        "get_settings",
        lambda: SimpleNamespace(
            dev_user_id_auth_enabled=True, environment="development"
        ),
    )


@pytest.mark.parametrize("name", ["", "   ", "x" * 151, "Bad\x00name"])
def test_profile_rejects_invalid_display_names(name):
    with pytest.raises(ValidationError):
        ProfileCreate(full_name=name)


def test_trimmed_names_and_unknown_role_fields():
    assert ProfileCreate(full_name="  Kiên  ").full_name == "Kiên"
    with pytest.raises(ValidationError):
        ProfileCreate(full_name="Reader", role="admin")


@pytest.mark.asyncio
async def test_new_profile_creates_user_and_preferences_in_one_transaction(monkeypatch):
    data = ProfileCreate(full_name="Reader")
    db = SimpleNamespace(
        scalar=AsyncMock(return_value=profile(data)), add=Mock(), flush=AsyncMock()
    )
    use_database(monkeypatch, db)
    result = await profile_service.create_profile(data)
    assert result["data"]["id"] == data.profile_id
    assert result["data"]["role"] == "user"
    params = db.scalar.call_args.args[0].compile().params
    assert params["role"] == "user" and params["is_verified"] is False
    preferences = db.add.call_args.args[0]
    assert isinstance(preferences, UserSetting)
    assert preferences.user_id == data.profile_id
    assert preferences.proactive_assistance_enabled is False
    db.flush.assert_awaited_once()


@pytest.mark.asyncio
async def test_retry_returns_same_profile_without_creating_settings_twice(monkeypatch):
    data = ProfileCreate(full_name="Reader")
    db = SimpleNamespace(
        scalar=AsyncMock(return_value=None),
        get=AsyncMock(return_value=profile(data)),
        add=Mock(),
    )
    use_database(monkeypatch, db)
    result = await profile_service.create_profile(data)
    assert result["data"]["id"] == data.profile_id
    db.add.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "values",
    [
        {"role": "admin"},
        {"status": "banned", "is_active": False},
        {"full_name": "Someone else"},
        {"email": "real@example.com"},
    ],
)
async def test_retry_cannot_attach_existing_or_moderated_accounts(monkeypatch, values):
    data = ProfileCreate(full_name="Reader")
    db = SimpleNamespace(
        scalar=AsyncMock(return_value=None),
        get=AsyncMock(return_value=profile(data, **values)),
        add=Mock(),
    )
    use_database(monkeypatch, db)
    with pytest.raises(AppException) as error:
        await profile_service.create_profile(data)
    assert error.value.code == "PROFILE_ID_CONFLICT"
    db.add.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "enabled, environment", [(False, "development"), (True, "production")]
)
async def test_onboarding_disabled_outside_user_id_development(
    monkeypatch, enabled, environment
):
    monkeypatch.setattr(
        profile_service,
        "get_settings",
        lambda: SimpleNamespace(
            dev_user_id_auth_enabled=enabled, environment=environment
        ),
    )
    with pytest.raises(AppException) as error:
        await profile_service.create_profile(ProfileCreate(full_name="Reader"))
    assert error.value.status == 404


@pytest.mark.asyncio
async def test_public_http_onboarding_accepts_a_name_without_identity_header(
    monkeypatch,
):
    application = FastAPI()
    application.include_router(profiles.router, prefix="/api/v1")
    data = ProfileCreate(full_name="New Reader")
    create = AsyncMock(return_value={"data": vars(profile(data))})
    monkeypatch.setattr(profiles, "create_profile", create)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/profiles",
            json={"full_name": data.full_name, "profile_id": str(data.profile_id)},
        )
        invalid = await client.post("/api/v1/profiles", json={"full_name": " "})
    assert response.status_code == 201
    assert response.json()["data"]["full_name"] == "New Reader"
    assert invalid.status_code == 422
    create.assert_awaited_once()


def test_same_name_generates_distinct_profile_ids():
    first, second = ProfileCreate(full_name="Reader"), ProfileCreate(full_name="Reader")
    assert first.profile_id != second.profile_id
    assert first.profile_id.version == 4


@pytest.mark.asyncio
async def test_profile_creation_is_ip_limited_even_with_a_spoofed_user_header(
    monkeypatch,
):
    application = FastAPI()
    application.include_router(profiles.router, prefix="/api/v1")
    data = ProfileCreate(full_name="Reader")
    monkeypatch.setattr(
        profiles,
        "create_profile",
        AsyncMock(return_value={"data": vars(profile(data))}),
    )
    monkeypatch.setattr(
        middleware,
        "get_settings",
        lambda: SimpleNamespace(
            dev_user_id_auth_enabled=True,
            auth_requests_per_minute=20,
            ai_requests_per_minute=30,
            api_requests_per_minute=120,
            validate_requests_per_minute=12,
        ),
    )
    limited = AsyncMock()
    monkeypatch.setattr(middleware, "enforce_rate", limited)

    @asynccontextmanager
    async def pipeline(**kwargs):
        yield SimpleNamespace(
            hincrby=Mock(), hincrbyfloat=Mock(), expire=Mock(), execute=AsyncMock()
        )

    monkeypatch.setattr(middleware.redis, "client", SimpleNamespace(pipeline=pipeline))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(
            app=middleware.OperationalMiddleware(application)
        ),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/api/v1/profiles",
            json={"full_name": "Reader"},
            headers={"X-User-ID": str(data.profile_id)},
        )
    assert response.status_code == 201
    limited.assert_awaited_once_with("127.0.0.1", "auth", 20)
