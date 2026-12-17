"""BE-20 terminal-frame usage parsing for the three provider adapters.

Uses the synthetic protocol wire (installed SDKs, mocked HTTP) to prove that
OpenAI (stream_options.include_usage), Anthropic (message_delta usage) and
Gemini (usageMetadata) populate `provider.usage`, that missing metadata stays
`None`, and that a trailing content chunk after the finish reason is relayed
in order (diag 2026-12-16: FPT/GLM gateways send genuine continuation — e.g.
the closing quiz-JSON tail — after `finish=stop`, so it must not be dropped)
while usage metadata from the terminal frames is still captured.
"""

import pytest

from app.core.ai.claude_adapter import ClaudeProvider
from app.core.ai.gemini_adapter import GeminiProvider
from app.core.ai.openai_adapter import OpenAIProvider
from tests.integration.provider_wire import ProviderWire

MESSAGES = [{"role": "user", "content": "Explain briefly."}]


async def collect(provider, model="test-model"):
    tokens = []
    async for token in provider.generate_stream(MESSAGES, model):
        tokens.append(token)
    return "".join(tokens)


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> ProviderWire:
    fixture = ProviderWire()
    fixture.install(monkeypatch)
    return fixture


@pytest.mark.asyncio
async def test_openai_usage_parsed_from_terminal_chunk(wire: ProviderWire) -> None:
    provider = OpenAIProvider("test-key")
    text = await collect(provider)
    assert text == wire.output
    assert provider.finish_reason == "stop"
    assert provider.usage == {"input_tokens": 7, "output_tokens": 13}


@pytest.mark.asyncio
async def test_openai_missing_usage_stays_none(wire: ProviderWire) -> None:
    wire.usage = None
    provider = OpenAIProvider("test-key")
    text = await collect(provider)
    assert text == wire.output
    assert provider.usage is None
    assert provider.finish_reason == "stop"


@pytest.mark.asyncio
async def test_openai_trailing_content_after_finish_is_relayed(
    wire: ProviderWire,
) -> None:
    """Late chunks after finish_reason are genuine continuation (FPT/GLM)."""
    wire.trailing = "LATE-REASONING-DELTA"
    provider = OpenAIProvider("test-key")
    text = await collect(provider)
    assert text == wire.output + "LATE-REASONING-DELTA"
    assert provider.finish_reason == "stop"
    assert provider.usage == {"input_tokens": 7, "output_tokens": 13}


@pytest.mark.asyncio
async def test_gemini_usage_parsed_from_usage_metadata(wire: ProviderWire) -> None:
    provider = GeminiProvider("test-key")
    text = await collect(provider)
    assert text == wire.output
    assert provider.finish_reason == "stop"
    assert provider.usage == {"input_tokens": 7, "output_tokens": 13}


@pytest.mark.asyncio
async def test_gemini_missing_usage_stays_none(wire: ProviderWire) -> None:
    wire.usage = None
    provider = GeminiProvider("test-key")
    text = await collect(provider)
    assert text == wire.output
    assert provider.usage is None


@pytest.mark.asyncio
async def test_gemini_trailing_text_after_finish_is_relayed(
    wire: ProviderWire,
) -> None:
    wire.trailing = "LATE-GEMINI-TEXT"
    provider = GeminiProvider("test-key")
    text = await collect(provider)
    assert text == wire.output + "LATE-GEMINI-TEXT"
    assert provider.usage == {"input_tokens": 7, "output_tokens": 13}


@pytest.mark.asyncio
async def test_claude_usage_parsed_from_message_frames(wire: ProviderWire) -> None:
    """The SDK aggregates message_start input_tokens with message_delta output."""
    provider = ClaudeProvider("test-key")
    text = await collect(provider)
    assert text == wire.output
    assert provider.finish_reason == "stop"
    assert provider.usage == {"input_tokens": 1, "output_tokens": 10}
