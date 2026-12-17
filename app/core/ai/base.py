"""Provider-neutral asynchronous generation interface."""

from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator

from app.core.ai.cleanup import shielded_cleanup


class BaseAIProvider(ABC):
    """A request-scoped adapter using only the current user's BYOK key."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.finish_reason: str | None = None
        # Terminal-frame usage metadata (BE-20): {"input_tokens", "output_tokens"}
        # with None values or entirely None when the provider omits it.
        self.usage: dict | None = None

    @abstractmethod
    async def generate_stream(
        self, messages: list[dict], model: str, max_tokens: int = 4096
    ) -> AsyncGenerator[str, None]:
        """Yield text chunks, closing upstream resources on cancellation."""
        yield ""

    async def generate_complete(
        self, messages: list[dict], model: str, max_tokens: int = 4096
    ) -> str:
        """Collect a bounded generation through the same no-retry pipeline."""
        parts = []
        size = 0
        stream = self.generate_stream(messages, model, max_tokens)
        try:
            async for chunk in stream:
                size += len(chunk)
                if size > 100000:
                    from app.core.exceptions import AppException

                    raise AppException(
                        502,
                        "UPSTREAM_AI_ERROR",
                        "Provider response exceeded the safe output limit",
                    )
                parts.append(chunk)
        finally:
            await shielded_cleanup(stream.aclose)
        if self.finish_reason != "stop":
            from app.core.exceptions import AppException

            raise AppException(
                502,
                "UPSTREAM_AI_ERROR",
                "Provider did not complete the response; retry manually",
            )
        text = "".join(parts)
        if not text.strip():
            from app.core.exceptions import AppException

            raise AppException(
                502, "UPSTREAM_AI_ERROR", "Provider returned no usable text"
            )
        return text

    async def probe_model(self, model: str) -> None:
        """Confirm a specific model actually serves requests (BE-33).

        Default implementation drains a minimal ping generation through this
        adapter's own streaming pipeline, so unknown or unsupported model names
        surface through the standard provider-error mapping. Adapters may
        override with a cheaper probe (the OpenAI adapter uses a one-token
        completion). The connection test calls this for every provider.
        """
        stream = self.generate_stream(
            [{"role": "user", "content": "ping"}], model
        )
        try:
            async for _ in stream:
                pass
        finally:
            await shielded_cleanup(stream.aclose)

    @abstractmethod
    async def validate_key(self) -> bool:
        """Perform a low-cost authentication check without saving invalid keys."""
        raise NotImplementedError
