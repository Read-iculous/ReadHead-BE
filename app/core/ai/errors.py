"""Normalize upstream failures without returning raw SDK errors or credentials."""

import asyncio

import httpx

from app.core.exceptions import AppException


def _provider_message(exc: Exception) -> str:
    """Extract a bounded public message fragment from an upstream response."""
    response = getattr(exc, "response", None)
    body = getattr(response, "text", None) or str(exc)
    if not isinstance(body, str):
        body = str(body)
    try:
        parsed = getattr(response, "json", lambda: None)()
        message = parsed.get("error", {}).get("message") if isinstance(
            parsed, dict
        ) else None
        if message:
            body = message
    except Exception:  # noqa: BLE001 - provider bodies are best-effort
        pass
    return body[:300]


def provider_error(exc: Exception, midstream: bool = False) -> AppException:
    """Map vendor transport/status exceptions to the shared error registry.

    Auth failures (401/403) map to ``403 UPSTREAM_KEY_INVALID`` when the stream
    is already running (mid-stream) so clients route to key management; the
    validate/pre-flight flows keep ``400 KEY_VALIDATION_FAILED``.
    """
    if isinstance(exc, AppException):
        return exc
    status = getattr(exc, "status_code", None)
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
    if (
        isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException))
        or "timeout" in type(exc).__name__.lower()
    ):
        return AppException(
            504, "UPSTREAM_AI_TIMEOUT", "AI provider timed out; retry manually"
        )
    if status in {402, 429}:
        return AppException(
            502,
            "UPSTREAM_QUOTA_EXCEEDED",
            "Provider quota or rate limit exceeded; check your provider account",
        )
    if status in {401, 403}:
        if midstream:
            return AppException(
                403, "UPSTREAM_KEY_INVALID", "Provider rejected the configured API key"
            )
        return AppException(
            400, "KEY_VALIDATION_FAILED", "Provider rejected the configured API key"
        )
    if status in {400, 404} and "model" in _provider_message(exc).lower():
        # Upstream unknown-model/deprecated-model rejection (BE-31): still
        # `502 UPSTREAM_AI_ERROR`, but carrying the provider's message so
        # users can correct their configured model.
        return AppException(
            502,
            "UPSTREAM_AI_ERROR",
            f"AI provider rejected the model: {_provider_message(exc)}",
        )
    return AppException(
        502,
        "UPSTREAM_AI_ERROR",
        "AI provider could not complete the request; retry manually",
    )
