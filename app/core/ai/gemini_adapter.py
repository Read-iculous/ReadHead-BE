"""Gemini asynchronous HTTP adapter; only fixed provider hosts are contacted."""

import json
import logging
import re
from collections.abc import AsyncGenerator

import httpx

from app.core.ai.base import BaseAIProvider
from app.core.ai.cleanup import shielded_context
from app.core.ai.errors import provider_error
from app.core.ai.formatter import HistoryFormatter
from app.core.exceptions import AppException

logger = logging.getLogger(__name__)


class GeminiProvider(BaseAIProvider):
    """Translate standard roles into Gemini content parts."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        # Filled from the terminal usageMetadata frame; None when absent.
        self.usage: dict | None = None

    async def generate_stream(
        self, messages: list[dict], model: str, max_tokens: int = 4096
    ) -> AsyncGenerator[str, None]:
        self.finish_reason = None
        self.usage = None
        # Content can arrive after the terminal finishReason frame on some
        # gateways (same failure class as the OpenAI adapter, diag 2026-12-16)
        # — it is genuine continuation and must not be dropped.
        if not re.fullmatch(r"[a-zA-Z0-9_.-]+", model):
            raise AppException(422, "VALIDATION_ERROR", "Invalid model name", "model")
        system, turns = HistoryFormatter.normalize(messages)
        payload = dict(
            contents=[
                dict(
                    role="model" if t["role"] == "assistant" else "user",
                    parts=[dict(text=t["content"])],
                )
                for t in turns
            ],
            systemInstruction=dict(parts=[dict(text=system)]),
            generationConfig=dict(maxOutputTokens=max_tokens),
        )
        try:
            async with shielded_context(
                httpx.AsyncClient(timeout=httpx.Timeout(45, connect=10))
            ) as client:
                async with shielded_context(
                    client.stream(
                        "POST",
                        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:streamGenerateContent",
                        params={"alt": "sse"},
                        headers={"x-goog-api-key": self.key},
                        json=payload,
                    )
                ) as response:
                    if response.is_error:
                        # Bound buffering before classifying an unread SSE response.
                        body = bytearray()
                        async for chunk in response.aiter_bytes():
                            body.extend(chunk[: max(0, 16384 - len(body))])
                            if len(body) >= 16384:
                                break
                        failure = httpx.Response(
                            response.status_code,
                            content=bytes(body),
                            request=response.request,
                        )
                        failure.raise_for_status()
                    response.raise_for_status()
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        event = json.loads(line[5:])
                        if "error" in event:
                            # Mid-stream failure frame (HTTP already 200):
                            # log the upstream detail server-side (bounded,
                            # the frame carries no credentials) and map the
                            # common statuses onto the shared error registry
                            # instead of swallowing them into a bare 502.
                            failure = event["error"]
                            detail = failure if isinstance(failure, dict) else {}
                            logger.warning(
                                "Gemini SSE error frame: code=%s status=%s message=%s",
                                detail.get("code"),
                                detail.get("status"),
                                str(detail.get("message", ""))[:300],
                            )
                            if detail.get("code") == 429 or detail.get("status") == "RESOURCE_EXHAUSTED":
                                raise AppException(
                                    502,
                                    "UPSTREAM_QUOTA_EXCEEDED",
                                    "Provider quota or rate limit exceeded; check your provider account",
                                )
                            if detail.get("code") in {401, 403}:
                                raise AppException(
                                    403,
                                    "UPSTREAM_KEY_INVALID",
                                    "Provider rejected the configured API key",
                                )
                            if detail.get("code") == 503 or detail.get("status") == "UNAVAILABLE":
                                # Provider-side overload/outage: re-prompting
                                # cannot fix it, so this must NOT share the
                                # retryable UPSTREAM_AI_ERROR code (the quiz
                                # corrective retry would double the wait).
                                raise AppException(
                                    503,
                                    "UPSTREAM_UNAVAILABLE",
                                    "Provider is temporarily overloaded; try again in a moment",
                                )
                            raise AppException(
                                502, "UPSTREAM_AI_ERROR", "Gemini generation failed"
                            )
                        for candidate in event.get("candidates", []):
                            for part in candidate.get("content", {}).get("parts", []):
                                if part.get("text"):
                                    yield part["text"]
                            reason = candidate.get("finishReason")
                            if isinstance(reason, str):
                                self.finish_reason = {
                                    "STOP": "stop",
                                    "MAX_TOKENS": "length",
                                }.get(reason, reason)
                        metadata = event.get("usageMetadata")
                        if isinstance(metadata, dict):
                            # Terminal frame; a later frame simply overwrites.
                            self.usage = dict(
                                input_tokens=metadata.get("promptTokenCount"),
                                output_tokens=metadata.get("candidatesTokenCount"),
                            )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise provider_error(exc, midstream=True) from exc

    async def validate_key(self) -> bool:
        """List available models using the user's key in a header."""
        try:
            async with shielded_context(httpx.AsyncClient(timeout=10)) as client:
                response = await client.get(
                    "https://generativelanguage.googleapis.com/v1beta/models",
                    headers={"x-goog-api-key": self.key},
                    params={"pageSize": 1},
                )
                response.raise_for_status()
                return True
        except httpx.HTTPError as exc:
            raise provider_error(exc) from exc
