"""BE-31: per-provider model whitelist rejects bogus models before dispatch."""

import pytest

from app.core.ai.factory import SUPPORTED_MODELS, ProviderFactory
from app.core.exceptions import AppException


@pytest.mark.parametrize(
    ("provider", "model"),
    [
        ("openai", "gpt-4o-mini"),
        ("openai", "gpt-4o"),
        ("gemini", "gemini-1.5-flash"),
        ("gemini", "gemini-1.5-pro"),
        ("gemini", "gemini-3.1-flash-lite-preview"),
        ("gemini", "gemini-3.5-flash-lite"),
        ("claude", "claude-3-5-sonnet-latest"),
        ("claude", "claude-3-5-sonnet"),
        ("claude", "claude-3-haiku"),
    ],
)
def test_whitelisted_models_pass(provider: str, model: str) -> None:
    ProviderFactory.validate_model(provider, model)


def test_bogus_model_is_rejected_with_field() -> None:
    with pytest.raises(AppException) as exc_info:
        ProviderFactory.validate_model("openai", "nonexistent-model")
    error = exc_info.value
    assert error.status == 400
    assert error.code == "UNSUPPORTED_MODEL"
    assert error.field == "model"


def test_models_are_provider_scoped() -> None:
    # A valid model for one provider must not pass for another.
    with pytest.raises(AppException) as exc_info:
        ProviderFactory.validate_model("claude", "gpt-4o-mini")
    assert exc_info.value.code == "UNSUPPORTED_MODEL"


def test_every_provider_default_is_whitelisted() -> None:
    from app.core.ai.factory import DEFAULT_MODELS

    for provider, model in DEFAULT_MODELS.items():
        assert model in SUPPORTED_MODELS[provider]
