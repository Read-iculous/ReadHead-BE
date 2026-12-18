"""Unit tests for quiz_service model-output parsing (F-QUIZ-JSON 2026-12-16).

Reasoning models behind OpenAI-compatible gateways (GLM-5.3 via custom
providers) intermittently wrap the quiz JSON in markdown fences/prose or
emit malformed strings while still reporting finish_reason=stop. The parser
must recover fenced/prose-wrapped payloads; genuinely broken JSON still
raises so the service can run its one corrective retry.
"""

import pytest
from pydantic import ValidationError

from app.services.quiz_service import extract_json_object, parse_generated_quiz

VALID = (
    '{"questions":['
    '{"question_id":1,"question_text":"Q1?","options":["a","b","c","d"],'
    '"correct_option":0,"explanation":"e"},'
    '{"question_id":2,"question_text":"Q2?","options":["a","b","c","d"],'
    '"correct_option":1,"explanation":"e"},'
    '{"question_id":3,"question_text":"Q3?","options":["a","b","c","d"],'
    '"correct_option":2,"explanation":"e"}]}'
)


def test_parse_valid_bare_json() -> None:
    questions = parse_generated_quiz(VALID)
    assert [q["question_id"] for q in questions] == [1, 2, 3]


def test_parse_recovers_markdown_fenced_payload() -> None:
    wrapped = f"```json\n{VALID}\n```"
    assert len(parse_generated_quiz(wrapped)) == 3


def test_parse_recovers_prose_wrapped_payload() -> None:
    wrapped = f"Here is the quiz you asked for:\n\n{VALID}\n\nHope this helps!"
    assert len(parse_generated_quiz(wrapped)) == 3


def test_extract_json_object_returns_innermost_slice() -> None:
    raw = f'prefix {VALID} suffix'
    assert extract_json_object(raw) == VALID


def test_extract_json_object_passthrough_without_braces() -> None:
    assert extract_json_object("plain refusal text") == "plain refusal text"


def test_parse_rejects_duplicate_question_ids() -> None:
    dup = VALID.replace('"question_id":2', '"question_id":1')
    with pytest.raises(ValueError, match="duplicate question_id"):
        parse_generated_quiz(dup)


def test_parse_rejects_wrong_option_count() -> None:
    bad = VALID.replace('["a","b","c","d"],\n', '["a","b","c"],', 1)
    bad = VALID.replace('"options":["a","b","c","d"]', '"options":["a","b","c"]', 1)
    with pytest.raises(ValidationError):
        parse_generated_quiz(bad)


def test_parse_rejects_truncated_json() -> None:
    with pytest.raises(ValidationError):
        parse_generated_quiz(VALID[: len(VALID) // 2])


def test_generate_request_model_override_fields() -> None:
    """F-MODEL-2: optional provider/model overrides on QuizGenerateRequest.

    Absent fields keep the account default (content-script triggers);
    present fields must pass the Provider Literal and text bounds.
    """
    from app.schemas.quiz import QuizGenerateRequest

    base = dict(
        page_url="https://a.test/x",
        page_text="word " * 25,
    )
    # Omitted overrides stay None ? account default path.
    plain = QuizGenerateRequest(**base)
    assert plain.provider is None and plain.model is None

    # Explicit pick rides along (Side Panel ModelSelector selection).
    picked = QuizGenerateRequest(**base, provider="gemini", model="gemini-3.5-flash")
    assert picked.provider == "gemini"
    assert picked.model == "gemini-3.5-flash"

    # Unknown provider ? 422 VALIDATION_ERROR with the offending field.
    with pytest.raises(ValidationError) as err:
        QuizGenerateRequest(**base, provider="mystery")
    assert "provider" in str(err.value)

    # Blank model string rejected (min_length=1).
    with pytest.raises(ValidationError):
        QuizGenerateRequest(**base, provider="gemini", model="")


def test_proactive_request_model_override_fields() -> None:
    """F-MODEL-2: optional provider/model overrides on ProactiveSuggestRequest
    (same contract as the quiz request — absent keeps the account default)."""
    from app.schemas.ai import ProactiveSuggestRequest

    base = dict(
        page_url="https://a.test/x",
        paragraph_text="đoạn văn đủ dài để vượt qua min_length",
        dwell_time_seconds=30,
    )
    plain = ProactiveSuggestRequest(**base)
    assert plain.provider is None and plain.model is None

    picked = ProactiveSuggestRequest(**base, provider="gemini", model="gemini-3.5-flash")
    assert picked.provider == "gemini"
    assert picked.model == "gemini-3.5-flash"

    with pytest.raises(ValidationError) as err:
        ProactiveSuggestRequest(**base, provider="mystery")
    assert "provider" in str(err.value)

    with pytest.raises(ValidationError):
        ProactiveSuggestRequest(**base, provider="gemini", model="")
