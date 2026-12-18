"""HTTP stream failures are bounded, classified and never expose credentials."""

import httpx
import pytest

from app.core.ai.errors import provider_error


@pytest.mark.parametrize("status", [400, 404, 500])
def test_unread_http_error_does_not_raise_or_expose_request(status):
    request = httpx.Request("GET", "https://example.com/?key=secret-key")
    response = httpx.Response(
        status,
        request=request,
        stream=httpx.ByteStream(b'{"error":{"message":"model not found"}}'),
    )
    with pytest.raises(httpx.HTTPStatusError) as failure:
        response.raise_for_status()
    result = provider_error(failure.value, midstream=True)
    assert result.code == "UPSTREAM_AI_ERROR"
    assert "secret-key" not in result.detail


def test_buffered_model_error_has_actionable_safe_message():
    request = httpx.Request("GET", "https://example.com")
    response = httpx.Response(
        404,
        request=request,
        json={"error": {"message": "model secret-key is not available"}},
    )
    with pytest.raises(httpx.HTTPStatusError) as failure:
        response.raise_for_status()
    result = provider_error(failure.value, midstream=True)
    assert "model" in result.detail
    assert "settings" in result.detail
    assert "secret-key" not in result.detail


@pytest.mark.asyncio
async def test_gemini_stream_error_is_classified_before_the_response_closes(
    monkeypatch,
):
    from app.core.ai import gemini_adapter
    from app.core.exceptions import AppException

    original = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            404,
            request=request,
            json={"error": {"message": "model not available secret-key"}},
        )
    )
    monkeypatch.setattr(
        gemini_adapter.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=transport, **kwargs),
    )
    provider = gemini_adapter.GeminiProvider("secret-key")
    with pytest.raises(AppException) as failure:
        _ = [
            part
            async for part in provider.generate_stream(
                [{"role": "user", "content": "Explain this."}], "missing-model"
            )
        ]
    assert "configured model" in failure.value.detail
    assert "secret-key" not in failure.value.detail


@pytest.mark.asyncio
async def test_gemini_keeps_text_on_terminal_frame_but_relays_later_text(monkeypatch):
    from app.core.ai import gemini_adapter

    original = httpx.AsyncClient
    body = 'data: {"candidates":[{"content":{"parts":[{"text":"final text"}]},"finishReason":"STOP"}]}\n\ndata: {"candidates":[{"content":{"parts":[{"text":"late"}]}}]}\n\n'
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, request=request, content=body)
    )
    monkeypatch.setattr(
        gemini_adapter.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=transport, **kwargs),
    )
    provider = gemini_adapter.GeminiProvider("test-key")
    assert (
        "".join(
            [
                part
                async for part in provider.generate_stream(
                    [{"role": "user", "content": "Explain this."}], "test-model"
                )
            ]
        )
        == "final textlate"
    )
    assert provider.finish_reason == "stop"


@pytest.mark.asyncio
async def test_gemini_midstream_503_frame_maps_to_unavailable_not_retryable(monkeypatch):
    """Provider overload (Gemini 'high demand', 2026-12-18): the mid-stream
    503 frame must map to 503 UPSTREAM_UNAVAILABLE — deliberately NOT the
    retryable UPSTREAM_AI_ERROR, whose corrective retry doubled the wait."""
    from app.core.ai import gemini_adapter
    from app.core.exceptions import AppException

    original = httpx.AsyncClient
    body = (
        'data: {"error":{"code":503,"status":"UNAVAILABLE",'
        '"message":"This model is currently experiencing high demand."}}\n\n'
    )
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, request=request, content=body)
    )
    monkeypatch.setattr(
        gemini_adapter.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=transport, **kwargs),
    )
    provider = gemini_adapter.GeminiProvider("test-key")
    with pytest.raises(AppException) as failure:
        _ = [
            part
            async for part in provider.generate_stream(
                [{"role": "user", "content": "Explain this."}], "test-model"
            )
        ]
    assert failure.value.status == 503
    assert failure.value.code == "UPSTREAM_UNAVAILABLE"
    assert "overloaded" in failure.value.detail


@pytest.mark.asyncio
async def test_gemini_midstream_auth_frame_maps_to_key_invalid(monkeypatch):
    """A mid-stream 401 frame must map to 403 UPSTREAM_KEY_INVALID (fast-fail,
    route to key management) instead of the generic 502."""
    from app.core.ai import gemini_adapter
    from app.core.exceptions import AppException

    original = httpx.AsyncClient
    body = 'data: {"error":{"code":401,"status":"UNAUTHENTICATED","message":"bad key"}}\n\n'
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, request=request, content=body)
    )
    monkeypatch.setattr(
        gemini_adapter.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=transport, **kwargs),
    )
    provider = gemini_adapter.GeminiProvider("test-key")
    with pytest.raises(AppException) as failure:
        _ = [
            part
            async for part in provider.generate_stream(
                [{"role": "user", "content": "Explain this."}], "test-model"
            )
        ]
    assert failure.value.status == 403
    assert failure.value.code == "UPSTREAM_KEY_INVALID"


def test_google_invalid_key_400_maps_to_key_validation_failed():
    """Real-E2E discovery: Google signals a bad credential with 400 'API key
    not valid' (not 401) — the validate probe must return
    400 KEY_VALIDATION_FAILED, never 502 'temporarily unreachable'."""
    request = httpx.Request("GET", "https://generativelanguage.googleapis.com/v1beta/models")
    response = httpx.Response(
        400,
        request=request,
        json={"error": {"message": "API key not valid. Please pass a valid API key."}},
    )
    with pytest.raises(httpx.HTTPStatusError) as failure:
        response.raise_for_status()
    result = provider_error(failure.value, midstream=False)
    assert result.status == 400
    assert result.code == "KEY_VALIDATION_FAILED"


def test_gemini_validate_key_rejects_bad_credential_with_key_validation_failed(monkeypatch):
    from app.core.ai import gemini_adapter
    from app.core.exceptions import AppException

    original = httpx.AsyncClient
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            400,
            request=request,
            json={"error": {"message": "API key not valid. Please pass a valid API key."}},
        )
    )
    monkeypatch.setattr(
        gemini_adapter.httpx,
        "AsyncClient",
        lambda **kwargs: original(transport=transport, **kwargs),
    )
    provider = gemini_adapter.GeminiProvider("garbage-key-value-123")
    with pytest.raises(AppException) as failure:
        import asyncio

        asyncio.run(provider.validate_key())
    assert failure.value.status == 400
    assert failure.value.code == "KEY_VALIDATION_FAILED"
