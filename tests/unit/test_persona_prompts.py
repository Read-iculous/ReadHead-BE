"""BE-35: persona steering of the composed system prompt."""

import pytest

from app.core.ai.grounding import build_messages, persona_instruction

PERSONAS = {
    "student": "Audience: student",
    "researcher": "Audience: researcher",
    "accessibility": "Audience: reader needing accessibility support",
    "language_learner": "Audience: language learner",
}


def system_content(messages: list[dict]) -> str:
    assert messages[0]["role"] == "system"
    return messages[0]["content"]


@pytest.mark.parametrize(("persona", "marker"), sorted(PERSONAS.items()))
def test_persona_fragment_included(persona: str, marker: str) -> None:
    messages, _ = build_messages(
        "explain", "Page text", "selected", "why?", [], "vi", "standard", persona
    )
    assert marker in system_content(messages)


def test_general_persona_adds_no_fragment() -> None:
    messages, _ = build_messages(
        "explain", "Page text", "selected", "why?", [], "vi", "standard", "general"
    )
    assert "Audience:" not in system_content(messages)


def test_default_and_none_persona_add_no_fragment() -> None:
    for persona in (None, ""):
        messages, _ = build_messages(
            "explain", "Page text", "selected", "why?", [], "vi", "standard", persona
        )
        assert "Audience:" not in system_content(messages)


def test_unknown_persona_falls_back_to_no_fragment() -> None:
    # An unknown persona must never crash prompt composition; the DB CHECK
    # constraint and the schema Literal both prevent it from being stored.
    assert persona_instruction("wizard") == ""
    messages, _ = build_messages(
        "explain", "Page text", "selected", "why?", [], "vi", "standard", "wizard"
    )
    assert "Audience:" not in system_content(messages)


def test_persona_composes_with_translate_and_level() -> None:
    messages, _ = build_messages(
        "translate", "Page text", "selected", "", [], "en", "simple", "accessibility"
    )
    content = system_content(messages)
    assert "Audience: reader needing accessibility support" in content
    assert "When translating" in content
    assert "Explanation depth: simple" in content
