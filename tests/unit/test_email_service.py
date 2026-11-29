"""Resend transport retry policy and configuration gating (BE-19)."""

import httpx
import pytest

from app.services import email_service


@pytest.fixture(autouse=True)
def fast_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Remove sleep latency and force the configured state for transport tests."""
    monkeypatch.setattr(email_service, "BACKOFF_SECONDS", (0, 0, 0))
    monkeypatch.setattr(email_service, "configured", lambda: True)


async def test_success_without_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"id": "test"})

    monkeypatch.setattr(
        email_service, "_client", lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )
    assert await email_service.send_email("a@b.co", "s", "<p>hi</p>")
    assert len(calls) == 1
    assert calls[0].url == "https://api.resend.com/emails"


async def test_retries_server_errors_then_succeeds(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) < 3:
            return httpx.Response(500)
        return httpx.Response(200, json={"id": "test"})

    monkeypatch.setattr(
        email_service, "_client", lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )
    assert await email_service.send_email("a@b.co", "s", "<p>hi</p>")
    assert len(calls) == 3


async def test_no_retry_on_client_error(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(422, json={"message": "validation_error"})

    monkeypatch.setattr(
        email_service, "_client", lambda: httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        )
    )
    assert await email_service.send_email("a@b.co", "s", "<p>hi</p>") is False
    assert len(calls) == 1


async def test_dispatch_unconfigured_never_schedules(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(email_service, "configured", lambda: False)
    assert email_service.dispatch("verification", "a@b.co", "token") is False
    assert not email_service._tasks
