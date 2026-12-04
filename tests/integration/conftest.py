"""Opt-in real PostgreSQL/Redis fixtures; external providers use wire mocks."""

import os
from collections.abc import AsyncIterator
from copy import copy
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from pydantic import SecretStr
from redis.asyncio import Redis
from sqlalchemy import delete
from sqlalchemy import update as sa_update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core import database, redis
from app.core.config import get_settings
from app.main import app
from app.models.user import User
from app.services import email_service
from tests.integration.provider_wire import ProviderWire


@pytest.fixture(autouse=True)
def no_email_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never deliver real mail during tests; dispatch outcomes are asserted directly."""

    async def fail_send(to: str, subject: str, html: str) -> bool:
        return False

    monkeypatch.setattr(email_service, "send_email", fail_send)
    # A local .env may carry a live RESEND_API_KEY; the suite asserts the
    # unconfigured dispatch flag regardless of developer machine configuration.
    # Patch the settings source itself so module-level aliases
    # (`from email_service import configured`) observe the same state.
    cfg = get_settings().model_copy(update=dict(resend_api_key=SecretStr("")))
    monkeypatch.setattr(email_service, "get_settings", lambda: cfg)


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> ProviderWire:
    """Mock external HTTP responses while using installed SDK implementations."""
    fixture = ProviderWire()
    fixture.install(monkeypatch)
    # The synthetic wire model is not a real provider model; admit it only
    # under the wire fixture so BE-31 whitelist checks stay production-real
    # in every other context.
    from app.core.ai import factory

    monkeypatch.setattr(
        factory,
        "SUPPORTED_MODELS",
        {
            provider: models | {"test-model"}
            for provider, models in factory.SUPPORTED_MODELS.items()
        },
    )
    return fixture


@pytest_asyncio.fixture
async def system(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[SimpleNamespace]:
    """Use actual auth, services, SQL transactions and Redis with owned test accounts."""
    if os.getenv("READHEAD_FULL_INTEGRATION") != "1":
        pytest.skip(
            "Set READHEAD_FULL_INTEGRATION=1 with disposable DATABASE_URL/REDIS_URL"
        )
    cfg = get_settings()
    engine = create_async_engine(cfg.database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    cache = Redis.from_url(cfg.redis_url, decode_responses=True)
    await cache.ping()
    monkeypatch.setattr(database, "SessionLocal", sessions)
    monkeypatch.setattr(redis, "client", cache)
    application = copy(app)
    application.middleware_stack = None
    emails: list[str] = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=application, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:

        async def account(admin: bool = False) -> dict:
            email = f"flow-test-{uuid4().hex}@example.com"
            emails.append(email)
            password = "Disposable-flow-test-password-123"
            if admin:
                from app.cli.create_admin import create

                await create(email, password)
            else:
                created = await client.post(
                    "/api/v1/auth/register", json={"email": email, "password": password}
                )
                assert created.status_code == 201
            # BE-19 gates login on verification; test accounts verify instantly
            # out-of-band exactly like a clicked emailed link would.
            async with sessions.begin() as db:
                await db.execute(
                    sa_update(User).where(User.email == email).values(is_verified=True)
                )
            response = await client.post(
                "/api/v1/auth/login", json={"email": email, "password": password}
            )
            assert response.status_code == 200
            tokens = response.json()["data"]
            headers = {"Authorization": "Bearer " + tokens["access_token"]}
            profile = await client.get("/api/v1/users/me", headers=headers)
            assert profile.status_code == 200
            return dict(
                id=profile.json()["data"]["id"],
                email=email,
                password=password,
                headers=headers,
                tokens=tokens,
            )

        try:
            yield SimpleNamespace(
                http=client, db=sessions, cache=cache, account=account, emails=emails
            )
        finally:
            async with sessions.begin() as db:
                await db.execute(delete(User).where(User.email.in_(emails)))
            await cache.aclose()
            await engine.dispose()
