"""Provider factory keeping vendor SDKs out of business services."""

from app.core.ai.base import BaseAIProvider
from app.core.ai.claude_adapter import ClaudeProvider
from app.core.ai.gemini_adapter import GeminiProvider
from app.core.ai.openai_adapter import OpenAIProvider
from app.core.exceptions import AppException

# BE-33: models are no longer whitelisted — every model name accepted by the
# chosen provider (or a custom OpenAI-compatible endpoint) is allowed, and an
# upstream unknown/deprecated model surfaces as `502 UPSTREAM_AI_ERROR`.
# These are only the fallback defaults used when the user has not picked one.
DEFAULT_MODELS: dict[str, str | None] = {
    "openai": "gpt-4o-mini",
    "gemini": "gemini-3.5-flash-lite",
    "claude": "claude-3-5-sonnet-latest",
    # A custom endpoint has no universal default; the user must pick the
    # model validated by the connection probe (see api_key_service).
    "custom": None,
}


class ProviderFactory:
    """Select a request-scoped adapter from documented provider names."""

    @staticmethod
    def create(
        provider: str, key: str, base_url: str | None = None
    ) -> BaseAIProvider:
        """Inject the decrypted user key only into its chosen adapter."""
        classes: dict[str, type[BaseAIProvider]] = {
            "openai": OpenAIProvider,
            "gemini": GeminiProvider,
            "claude": ClaudeProvider,
            "custom": OpenAIProvider,
        }
        if provider not in classes:
            raise AppException(400, "UNSUPPORTED_PROVIDER", "Provider is not supported")
        if provider == "custom":
            if not base_url:
                raise AppException(
                    400,
                    "INVALID_PROVIDER_MODEL_PAIR",
                    "The custom provider requires a stored base_url",
                    "base_url",
                )
            return OpenAIProvider(key, base_url)
        return classes[provider](key)
