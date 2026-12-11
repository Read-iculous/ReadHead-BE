"""Normalize upstream failures without returning raw SDK errors or credentials."""

import asyncio

import httpx

from app.core.exceptions import AppException


def _provider_message(exc: Exception) -> str:
    """Extract a bounded public message fragment from an upstream response."""
    response = getattr(exc, "response", None)
    # Streaming HTTP errors may have no buffered body. Never stringify the
    # exception: SDK errors can contain request URLs and credentials.
    try:
        parsed = response.json() if response is not None else None
        error = parsed.get("error") if isinstance(parsed, dict) else None
        message = error.get("message") if isinstance(error, dict) else None
        return message[:300] if isinstance(message, str) else ""
    except (httpx.ResponseNotRead, ValueError, AttributeError):
        return ""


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
    if status == 400 and "api key" in _provider_message(exc).lower():
        # Google signals an invalid credential with 400 "API key not valid"
        # (NOT 401) — real-E2E discovery: without this branch a typo'd key
        # surfaced as 502 "temporarily unreachable" on the Test-Key probe.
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
            "AI provider rejected the configured model; choose an available model in settings",
        )
    return AppException(
        502,
        "UPSTREAM_AI_ERROR",
        "AI provider could not complete the request; retry manually",
    )
