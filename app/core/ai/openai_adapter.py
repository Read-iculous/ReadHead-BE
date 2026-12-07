"""OpenAI SDK adapter with all automatic request retries disabled."""

from collections.abc import AsyncGenerator
from typing import cast

import openai
from openai.types.chat import ChatCompletionMessageParam

from app.core.ai.base import BaseAIProvider
from app.core.ai.cleanup import shielded_cleanup, shielded_context
from app.core.ai.errors import provider_error


class OpenAIProvider(BaseAIProvider):
    """Request-scoped asynchronous OpenAI streaming."""

    def __init__(self, key: str, base_url: str | None = None) -> None:
        super().__init__(key)
        # Optional OpenAI-compatible endpoint (custom provider, BE-33):
        # unset for OpenAI itself, the user's endpoint for `custom`.
        self.base_url = base_url
        # Populated from the terminal usage chunk; None when metadata is absent.
        self.usage: dict | None = None

    async def generate_stream(
        self, messages: list[dict], model: str
    ) -> AsyncGenerator[str, None]:
        self.finish_reason = None
        self.usage = None
        # Some OpenAI-compatible hosts (vLLM/LiteLLM gateways, aggregators)
        # send trailing reasoning-only or content chunks after the terminal
        # finish_reason frame. Relaying them breaks strict SSE consumers with
        # "received content after the finish reason", so everything after the
        # terminal reason is absorbed while the stream is still consumed to
        # receive the usage chunk (empty choices).
        finished = False
        try:
            async with shielded_context(
                openai.AsyncOpenAI(
                    api_key=self.key,
                    base_url=self.base_url,
                    max_retries=0,
                    timeout=45,
                )
            ) as client:
                stream = await client.chat.completions.create(
                    model=model,
                    messages=cast(list[ChatCompletionMessageParam], messages),
                    stream=True,
                    stream_options={"include_usage": True},
                    max_tokens=4096,
                )
                try:
                    async for event in stream:
                        event_usage = getattr(event, "usage", None)
                        if event.choices:
                            choice = event.choices[0]
                            reason = getattr(choice, "finish_reason", None)
                            if reason is not None:
                                self.finish_reason = reason
                                finished = True
                            if choice.delta.content and not finished:
                                yield choice.delta.content
                        if event_usage is not None:
                            # Terminal usage chunk (choices is empty on it).
                            self.usage = dict(
                                input_tokens=event_usage.prompt_tokens,
                                output_tokens=event_usage.completion_tokens,
                            )
                finally:
                    await shielded_cleanup(stream.close)
        except (openai.APIError, ValueError) as exc:
            raise provider_error(exc, midstream=True) from exc

    async def validate_key(self) -> bool:
        """Validate authentication without creating a completion."""
        try:
            async with shielded_context(
                openai.AsyncOpenAI(
                    api_key=self.key,
                    base_url=self.base_url,
                    max_retries=0,
                    timeout=10,
                )
            ) as client:
                await client.models.list()
                return True
        except openai.APIError as exc:
            raise provider_error(exc) from exc

    async def probe_model(self, model: str) -> None:
        """Confirm a specific model actually runs on this endpoint (BE-33).

        A one-token completion is the cheapest way to prove the model name is
        servable before the key is stored; failures map through the shared
        provider-error registry.
        """
        try:
            async with shielded_context(
                openai.AsyncOpenAI(
                    api_key=self.key,
                    base_url=self.base_url,
                    max_retries=0,
                    timeout=20,
                )
            ) as client:
                await client.chat.completions.create(
                    model=model,
                    messages=[{"role": "user", "content": "ping"}],
                    max_tokens=1,
                )
        except (openai.APIError, ValueError) as exc:
            raise provider_error(exc) from exc
