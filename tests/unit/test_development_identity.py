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


@pytest.mark.parametrize("enabled, expected_operations", [(True, 48), (False, 57)])
def test_startup_selects_only_the_configured_auth_flow(enabled, expected_operations):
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
from app.core.config import get_settings
schema = app.openapi()
enabled = os.environ['DEV_USER_ID_AUTH_ENABLED'] == 'true'
operations = sum(method in {'get','post','patch','delete','put'} for path in schema['paths'].values() for method in path)
assert operations == int(os.environ['EXPECTED_OPERATIONS']), operations
assert any(path.startswith('/api/v1/auth/') for path in schema['paths']) != enabled
assert (get_current_user is get_user_by_id) == enabled
assert (get_current_user is get_user_from_jwt) != enabled
profile = schema['paths']['/api/v1/users/me']['get']
if enabled:
    assert not profile.get('security'), profile
    assert 'HTTPBearer' not in schema.get('components', {}).get('securitySchemes', {})
    assert any(p['name'] == 'X-User-ID' and p['in'] == 'header' for p in profile['parameters'])
    assert get_settings().jwt_secret_key.get_secret_value() == ''
else:
    assert profile['security'] == [{'HTTPBearer': []}], profile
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
