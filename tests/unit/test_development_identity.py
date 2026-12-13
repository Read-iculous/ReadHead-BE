"""Local user-ID admission remains opt-in and rechecks active account state."""

import os
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import Depends, FastAPI
from fastapi.responses import JSONResponse

from app.core import auth
from app.core.config import Settings
from app.core.exceptions import AppException


@pytest.mark.asyncio
async def test_disabled_user_id_header_does_not_bypass_bearer(monkeypatch):
    monkeypatch.setattr(
        auth, "get_settings", lambda: SimpleNamespace(dev_user_id_auth_enabled=False)
    )
    with pytest.raises(AppException) as error:
        await auth.get_user_by_id(str(uuid4()))
    assert error.value.status == 401


@pytest.mark.asyncio
async def test_local_identity_checks_existing_active_user_without_creating_tokens(
    monkeypatch,
):
    uid = uuid4()
    user = SimpleNamespace(id=uid, role="user", status="active", is_active=True)
    db = SimpleNamespace(get=AsyncMock(return_value=user))

    @asynccontextmanager
    async def transaction():
        yield db

    monkeypatch.setattr(
        auth, "get_settings", lambda: SimpleNamespace(dev_user_id_auth_enabled=True)
    )
    monkeypatch.setattr(auth, "transaction", transaction)
    principal = await auth.get_user_by_id(str(uid))
    assert principal.user_id == uid and principal.development
    assert db.get.await_count == 1
    user.status = "banned"
    with pytest.raises(AppException) as error:
        await auth.revalidate_principal(db, principal)
    assert error.value.code == "USER_SUSPENDED"


@pytest.mark.asyncio
async def test_malformed_local_id_is_rejected_before_database_access(monkeypatch):
    monkeypatch.setattr(
        auth, "get_settings", lambda: SimpleNamespace(dev_user_id_auth_enabled=True)
    )
    with pytest.raises(AppException) as error:
        await auth.get_user_by_id("not-a-uuid")
    assert error.value.code == "UNAUTHORIZED"


def test_local_identity_mode_cannot_start_in_production():
    with pytest.raises(ValueError, match="only allowed in development"):
        Settings(environment="production", dev_user_id_auth_enabled=True)


def test_development_defaults_to_user_id_without_jwt_secret(monkeypatch):
    monkeypatch.delenv("DEV_USER_ID_AUTH_ENABLED", raising=False)
    config = Settings(_env_file=None, jwt_secret_key="")
    assert config.dev_user_id_auth_enabled is True
    assert config.jwt_secret_key.get_secret_value() == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled, expected_status", [(False, 401), (True, 200)])
async def test_http_header_admission_obeys_development_flag(
    monkeypatch, enabled, expected_status
):
    uid = uuid4()
    user = SimpleNamespace(id=uid, role="user", status="active", is_active=True)
    db = SimpleNamespace(get=AsyncMock(return_value=user))

    @asynccontextmanager
    async def transaction():
        yield db

    monkeypatch.setattr(
        auth, "get_settings", lambda: SimpleNamespace(dev_user_id_auth_enabled=enabled)
    )
    monkeypatch.setattr(auth, "transaction", transaction)
    app = FastAPI()

    @app.exception_handler(AppException)
    async def domain_error(request, error):
        return JSONResponse(error.payload(), status_code=error.status)

    @app.get("/identity")
    async def identity(principal=Depends(auth.get_user_by_id)):
        return {"user_id": str(principal.user_id), "development": principal.development}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/identity", headers={"X-User-ID": str(uid)})
    assert response.status_code == expected_status
    if enabled:
        assert response.json() == {"user_id": str(uid), "development": True}
    else:
        db.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_extension_preflight_allows_user_id_header():
    from app.main import app

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.options(
            "/api/v1/users/me",
            headers={
                "Origin": "chrome-extension://" + "a" * 32,
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "X-User-ID",
            },
        )
    assert response.status_code == 200
    assert "x-user-id" in response.headers["access-control-allow-headers"].lower()


@pytest.mark.asyncio
async def test_user_id_flow_does_not_fall_back_to_bearer(monkeypatch):
    monkeypatch.setattr(
        auth, "get_settings", lambda: SimpleNamespace(dev_user_id_auth_enabled=True)
    )
    application = FastAPI()

    @application.exception_handler(AppException)
    async def domain_error(request, error):
        return JSONResponse(error.payload(), status_code=error.status)

    @application.get("/identity")
    async def identity(principal=Depends(auth.get_user_by_id)):
        return {"user_id": str(principal.user_id)}

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application), base_url="http://test"
    ) as client:
        response = await client.get(
            "/identity", headers={"Authorization": "Bearer legacy-token"}
        )
    assert response.status_code == 401
    assert response.json()["detail"] == "X-User-ID header is required"


@pytest.mark.asyncio
async def test_dual_resolver_prefers_bearer_and_falls_back_to_user_id(monkeypatch):
    """ADR-01 dual delivery: Bearer wins when present; the extension's
    X-User-ID header is honored only in its absence."""
    principal = auth.Principal(uuid4(), uuid4(), "user")
    bearer_principal = auth.Principal(uuid4(), uuid4(), "user")
    jwt_mock = AsyncMock(return_value=bearer_principal)
    uid_mock = AsyncMock(return_value=principal)
    monkeypatch.setattr(auth, "get_user_from_jwt", jwt_mock)
    monkeypatch.setattr(auth, "get_user_by_id", uid_mock)

    from fastapi.security import HTTPAuthorizationCredentials

    credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials="tok")
    out = await auth.get_current_user(credentials=credentials, x_user_id=str(uuid4()))
    assert out is bearer_principal
    jwt_mock.assert_awaited_once_with(credentials)
    uid_mock.assert_not_awaited()

    out = await auth.get_current_user(credentials=None, x_user_id=str(uuid4()))
    assert out is principal
    uid_mock.assert_awaited_once()


@pytest.mark.parametrize("enabled, expected_operations", [(True, 59), (False, 58)])
def test_startup_registers_dual_delivery_with_opt_in_profiles(enabled, expected_operations):
    """Build the actual app/OpenAPI in a fresh process without database I/O."""
    environment = dict(os.environ)
    environment["DEV_USER_ID_AUTH_ENABLED"] = str(enabled).lower()
    environment["ENVIRONMENT"] = "development"
    if enabled:
        # The new default needs encryption, but not a legacy JWT signing secret.
        environment.pop("JWT_SECRET_KEY", None)
    script = """
import os
from app.main import app
from app.core.auth import get_current_user, get_user_by_id, get_user_from_jwt
schema = app.openapi()
enabled = os.environ['DEV_USER_ID_AUTH_ENABLED'] == 'true'
operations = sum(method in {'get','post','patch','delete','put'} for path in schema['paths'].values() for method in path)
assert operations == int(os.environ['EXPECTED_OPERATIONS']), operations
# ADR-01 dual delivery: portal JWT auth is ALWAYS registered; the dev
# User-ID onboarding router stays opt-in.
assert any(path.startswith('/api/v1/auth/') for path in schema['paths'])
assert any(path.startswith('/api/v1/profiles') for path in schema['paths']) == enabled
assert get_current_user not in (get_user_by_id, get_user_from_jwt)
profile = schema['paths']['/api/v1/users/me']['get']
assert profile['security'] == [{'HTTPBearer': []}], profile
params = {p['name'] for p in profile.get('parameters', [])}
assert 'X-User-ID' in params, params
"""
    environment["EXPECTED_OPERATIONS"] = str(expected_operations)
    environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[2])
    with TemporaryDirectory(prefix="readhead-auth-mode-") as directory:
        result = subprocess.run(
            [sys.executable, "-c", script],
            cwd=directory,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
        )
    assert result.returncode == 0, result.stdout + result.stderr
