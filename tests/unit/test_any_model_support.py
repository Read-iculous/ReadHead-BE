"""BE-33: any-model support and the custom OpenAI-compatible provider.

The model whitelist is gone — every non-blank model name within the length
bound is accepted and dispatched. These tests cover the replacement surface:
factory routing for the `custom` provider, request-schema validation of
`base_url`/`model`, and the settings normalization shared by PATCH and sync.
"""

import pytest
from pydantic import ValidationError

from app.core.ai.factory import DEFAULT_MODELS, ProviderFactory
from app.core.ai.openai_adapter import OpenAIProvider
from app.core.exceptions import AppException
from app.schemas.api_key import ApiKeyCreateRequest, ConnectionTestRequest
from app.schemas.user import UserSettingUpdateRequest
from tests.integration.provider_wire import ProviderWire


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> ProviderWire:
    fixture = ProviderWire()
    fixture.install(monkeypatch)
    return fixture


def test_every_provider_has_a_routing_entry() -> None:
    for provider in ("openai", "gemini", "claude", "custom"):
        assert provider in DEFAULT_MODELS


def test_unknown_provider_is_rejected() -> None:
    with pytest.raises(AppException) as exc_info:
        ProviderFactory.create("openrouter", "sk-test")
    assert exc_info.value.code == "UNSUPPORTED_PROVIDER"


def test_custom_provider_requires_base_url() -> None:
    with pytest.raises(AppException) as exc_info:
        ProviderFactory.create("custom", "sk-test")
    error = exc_info.value
    assert error.status == 400
    assert error.field == "base_url"


def test_custom_provider_passes_base_url_to_adapter() -> None:
    provider = ProviderFactory.create("custom", "sk-test", "https://gw.example.com/v1")
    assert isinstance(provider, OpenAIProvider)
    assert provider.base_url == "https://gw.example.com/v1"


def test_builtin_providers_ignore_base_url() -> None:
    provider = ProviderFactory.create("gemini", "ai-test")
    assert isinstance(provider, OpenAIProvider) is False


def test_custom_key_requires_base_url_and_model() -> None:
    with pytest.raises(ValidationError) as exc_info:
        ApiKeyCreateRequest(provider="custom", api_key="sk-custom-test-key")
    message = str(exc_info.value)
    assert "base_url" in message and "model" in message


def test_custom_key_valid_request_normalizes_base_url() -> None:
    request = ApiKeyCreateRequest(
        provider="custom",
        api_key="sk-custom-test-key",
        base_url="https://api.example.com/v1/",
        model="vendor/model-name",
    )
    assert request.base_url == "https://api.example.com/v1"
    assert request.model == "vendor/model-name"


def test_custom_key_rejects_non_http_base_url() -> None:
    with pytest.raises(ValidationError):
        ApiKeyCreateRequest(
            provider="custom",
            api_key="sk-custom-test-key",
            base_url="ftp://api.example.com",
            model="vendor/model-name",
        )


def test_custom_key_rejects_embedded_credentials() -> None:
    with pytest.raises(ValidationError):
        ApiKeyCreateRequest(
            provider="custom",
            api_key="sk-custom-test-key",
            base_url="https://user:pass@api.example.com/v1",
            model="vendor/model-name",
        )


def test_ssrf_guard_blocks_loopbase_and_metadata_hosts() -> None:
    """SSRF guard (§10.7): loopback/metadata endpoints are never accepted."""
    for url in (
        "http://localhost:8000/v1",
        "http://127.0.0.1:9000/v1",
        "http://169.254.169.254/latest/meta-data",
        "http://[::1]:9000/v1",
        "http://0.0.0.0:9000/v1",
    ):
        with pytest.raises(ValidationError):
            ConnectionTestRequest(
                provider="custom", api_key="sk-custom-test-key", base_url=url
            )


def test_ssrf_guard_allows_public_and_lan_gateways() -> None:
    """BYOK users probe their own infrastructure: LAN + public hosts stay OK,
    and unresolvable hostnames pass (surfaced later as unreachable)."""
    ConnectionTestRequest(
        provider="custom", api_key="sk-custom-test-key", base_url="https://api.example.com/v1"
    )
    ConnectionTestRequest(
        provider="custom", api_key="sk-custom-test-key", base_url="http://192.168.1.50:8000/v1"
    )
    ConnectionTestRequest(
        provider="custom",
        api_key="sk-custom-test-key",
        base_url="http://wire-custom-does-not-resolve.test/v1",
    )


def test_base_url_rejected_for_builtin_providers() -> None:
    with pytest.raises(ValidationError):
        ApiKeyCreateRequest(
            provider="openai",
            api_key="sk-openai-test-key",
            base_url="https://api.example.com/v1",
        )


def test_blank_model_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ApiKeyCreateRequest(
            provider="custom",
            api_key="sk-custom-test-key",
            base_url="https://api.example.com/v1",
            model="   ",
        )


def test_connection_test_defaults_to_stored_values() -> None:
    request = ConnectionTestRequest(provider="custom", model="vendor/model-name")
    assert request.api_key is None
    assert request.base_url is None


def test_connection_test_custom_with_key_requires_base_url() -> None:
    with pytest.raises(ValidationError):
        ConnectionTestRequest(
            provider="custom", api_key="sk-custom-test-key", model="m"
        )


def test_settings_bogus_model_is_now_accepted() -> None:
    """BE-33: the INVALID_PROVIDER_MODEL_PAIR whitelist check is gone."""
    from types import SimpleNamespace

    from app.services.common import settings_values

    row = SimpleNamespace(
        default_provider="openai",
        default_model="gpt-4o-mini",
        accessibility_profile={},
    )
    values = settings_values(row, {"default_model": "any-future-model"})
    assert values["default_model"] == "any-future-model"


def test_settings_switch_to_custom_requires_model() -> None:
    from types import SimpleNamespace

    from app.services.common import settings_values

    row = SimpleNamespace(
        default_provider="openai",
        default_model="gpt-4o-mini",
        accessibility_profile={},
    )
    with pytest.raises(AppException) as exc_info:
        settings_values(row, {"default_provider": "custom"})
    error = exc_info.value
    assert error.status == 422
    assert error.field == "default_model"


def test_settings_switch_to_custom_with_model_passes() -> None:
    from types import SimpleNamespace

    from app.services.common import settings_values

    row = SimpleNamespace(
        default_provider="openai",
        default_model="gpt-4o-mini",
        accessibility_profile={},
    )
    values = settings_values(
        row, {"default_provider": "custom", "default_model": "vendor/model"}
    )
    assert values["default_provider"] == "custom"
    assert values["default_model"] == "vendor/model"


def test_settings_schema_accepts_custom_provider() -> None:
    request = UserSettingUpdateRequest(
        version=1, default_provider="custom", default_model="vendor/model"
    )
    assert request.default_provider == "custom"


def test_settings_schema_still_rejects_unknown_providers() -> None:
    with pytest.raises(ValidationError):
        UserSettingUpdateRequest(version=1, default_provider="openrouter")


def test_every_provider_exposes_probe_model() -> None:
    """Connection-test probe (BE-33) must exist on every routed adapter."""
    for name in ("openai", "gemini", "claude"):
        provider = ProviderFactory.create(name, "test-key")
        assert callable(getattr(provider, "probe_model"))
    custom = ProviderFactory.create(
        "custom", "sk-test", "https://wire-custom.test/v1"
    )
    assert callable(getattr(custom, "probe_model"))


@pytest.mark.asyncio
async def test_default_probe_model_drains_gemini_stream(
    wire: ProviderWire,
) -> None:
    """Gemini has no one-token completion; the default probe streams a ping."""
    from app.core.ai.gemini_adapter import GeminiProvider

    provider = GeminiProvider("test-key")
    await provider.probe_model("test-model")
    assert any(
        call["host"] == "generativelanguage.googleapis.com"
        and call["method"] == "POST"
        for call in wire.calls
    )


@pytest.mark.asyncio
async def test_default_probe_model_drains_claude_stream(
    wire: ProviderWire,
) -> None:
    """Claude likewise uses the default ping-stream probe."""
    from app.core.ai.claude_adapter import ClaudeProvider

    provider = ClaudeProvider("test-key")
    await provider.probe_model("test-model")
    assert any(
        call["host"] == "api.anthropic.com" and call["method"] == "POST"
        for call in wire.calls
    )


@pytest.mark.asyncio
async def test_default_probe_model_surfaces_unknown_model(
    wire: ProviderWire,
) -> None:
    """A rejected model name maps through the shared provider-error registry."""
    from app.core.ai.claude_adapter import ClaudeProvider

    wire.status = 404
    wire.error_message = "Model test-model not found"
    provider = ClaudeProvider("test-key")
    with pytest.raises(AppException) as exc_info:
        await provider.probe_model("test-model")
    assert exc_info.value.code == "UPSTREAM_AI_ERROR"
