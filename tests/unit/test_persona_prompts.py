"""BE-35: persona steering of the composed system prompt."""

import pytest

from app.core.ai.grounding import (
    build_messages,
    level_instruction,
    persona_instruction,
)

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


# --- 3-axis composition: persona x level x purpose -------------------------


@pytest.mark.parametrize(
    ("level", "marker"),
    [
        ("simple", "Default to short answers"),
        ("standard", "Balance brevity and completeness"),
        ("expert", "Use domain terminology freely"),
    ],
)
def test_level_fragments_are_explicit_rules(level: str, marker: str) -> None:
    # The bare label alone ("Explanation depth: X") is too vague for the
    # model; each level must carry its own concrete default-depth rules.
    messages, _ = build_messages(
        "explain", "Page text", "selected", "why?", [], "vi", level, "general"
    )
    content = system_content(messages)
    assert marker in content
    assert f"Explanation depth: {level}" in content


def test_unknown_level_falls_back_to_standard() -> None:
    assert level_instruction(None) == level_instruction("standard")
    assert level_instruction("weird") == level_instruction("standard")
    messages, _ = build_messages(
        "explain", "Page text", "selected", "why?", [], "vi", "weird", "general"
    )
    assert "Balance brevity and completeness" in system_content(messages)


def test_chat_purpose_fragment_included_by_default() -> None:
    messages, _ = build_messages(
        "explain", "Page text", "selected", "why?", [], "vi", "standard", "general"
    )
    content = system_content(messages)
    assert "Purpose: interactive reading chat" in content
    assert "quiz" not in content.lower()


def test_quiz_purpose_fragment_included() -> None:
    messages, _ = build_messages(
        "chat", "Page text", "", "Generate a quiz", [], "vi", "standard", "general", "quiz"
    )
    content = system_content(messages)
    assert "Purpose: multiple-choice quiz generation" in content
    assert "realistic common misconceptions" in content
    assert "do not label questions with difficulty words" in content
    assert "Purpose: interactive reading chat" not in content


def test_quiz_purpose_composes_with_persona_and_level() -> None:
    # Quiz for a language_learner at simple level must carry all three axes:
    # vocabulary-in-context persona rules + short-answer defaults + quiz rules.
    messages, _ = build_messages(
        "chat", "Page text", "", "Generate a quiz", [], "vi", "simple", "language_learner", "quiz"
    )
    content = system_content(messages)
    assert "Audience: language learner" in content
    assert "Explanation depth: simple" in content
    assert "Purpose: multiple-choice quiz generation" in content


def test_persona_fragments_are_conditional_not_fixed_register() -> None:
    # The researcher persona must adapt to casual questions instead of
    # locking an academic register onto every reply (if-then role rules).
    messages, _ = build_messages(
        "explain", "Page text", "selected", "why?", [], "vi", "standard", "researcher"
    )
    content = system_content(messages)
    assert "Match the reply to the question" in content
    assert "without academic padding" in content
