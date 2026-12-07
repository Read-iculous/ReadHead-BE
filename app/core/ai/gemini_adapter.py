"""Gemini asynchronous HTTP adapter; only fixed provider hosts are contacted."""

import json
import re
from collections.abc import AsyncGenerator

import httpx

from app.core.ai.base import BaseAIProvider
from app.core.ai.cleanup import shielded_context
from app.core.ai.errors import provider_error
from app.core.ai.formatter import HistoryFormatter
from app.core.exceptions import AppException


class GeminiProvider(BaseAIProvider):
    """Translate standard roles into Gemini content parts."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        # Filled from the terminal usageMetadata frame; None when absent.
        self.usage: dict | None = None

    async def generate_stream(
        self, messages: list[dict], model: str
    ) -> AsyncGenerator[str, None]:
        self.finish_reason = None
        self.usage = None
        # Absorb any text arriving after the terminal finishReason frame, the
        # same "content after the finish reason" failure class as OpenAI
        # compatible hosts; keep consuming so usageMetadata is still seen.
        finished = False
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
            generationConfig=dict(maxOutputTokens=4096),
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
                            raise AppException(
                                502, "UPSTREAM_AI_ERROR", "Gemini generation failed"
                            )
                        for candidate in event.get("candidates", []):
                            for part in candidate.get("content", {}).get("parts", []):
                                if part.get("text") and not finished:
                                    yield part["text"]
                            reason = candidate.get("finishReason")
                            if isinstance(reason, str):
                                self.finish_reason = {
                                    "STOP": "stop",
                                    "MAX_TOKENS": "length",
                                }.get(reason, reason)
                                finished = True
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
