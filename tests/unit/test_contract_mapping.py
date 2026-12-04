"""BE-32: contract mapping unit tests (grade set/value split, settings pair)."""

from types import SimpleNamespace

import pytest

from app.core.exceptions import AppException
from app.services.common import settings_values
from app.services.quiz_service import grade

QUESTIONS = [
    dict(question_id=1, correct_option=0, explanation="e"),
    dict(question_id=2, correct_option=1, explanation="e"),
]


def test_grade_missing_answer_is_invalid_answer_set() -> None:
    with pytest.raises(AppException) as exc_info:
        grade(QUESTIONS, {"1": 0})
    assert exc_info.value.status == 422
    assert exc_info.value.code == "INVALID_ANSWER_SET"
    assert exc_info.value.field == "answers"


def test_grade_extra_and_foreign_answers_are_invalid_answer_set() -> None:
    with pytest.raises(AppException) as extra:
        grade(QUESTIONS, {"1": 0, "2": 1, "3": 0})
    assert extra.value.code == "INVALID_ANSWER_SET"
    with pytest.raises(AppException) as foreign:
        grade(QUESTIONS, {"1": 0, "999": 1})
    assert foreign.value.code == "INVALID_ANSWER_SET"


def test_grade_value_violations_stay_validation_error() -> None:
    with pytest.raises(AppException) as out_of_range:
        grade(QUESTIONS, {"1": 4, "2": 1})
    assert out_of_range.value.code == "VALIDATION_ERROR"
    with pytest.raises(AppException) as not_int:
        grade(QUESTIONS, {"1": True, "2": 1})
    assert not_int.value.code == "VALIDATION_ERROR"


def test_grade_well_formed_set_passes() -> None:
    result = grade(QUESTIONS, {"1": 0, "2": 0})
    assert result["score"] == 1


def row(**overrides) -> SimpleNamespace:
    base = dict(
        default_provider="openai",
        default_model="gpt-4o-mini",
        accessibility_profile={},
    )
    return SimpleNamespace(**{**base, **overrides})


def test_settings_pair_mismatch_is_rejected() -> None:
    with pytest.raises(AppException) as exc_info:
        settings_values(row(), {"default_model": "bogus-model"})
    error = exc_info.value
    assert error.status == 400
    assert error.code == "INVALID_PROVIDER_MODEL_PAIR"
    assert error.field == "default_model"


def test_settings_pair_valid_and_provider_switch_auto_resets_model() -> None:
    values = settings_values(row(), {"default_model": "gpt-4o"})
    assert values["default_model"] == "gpt-4o"
    switched = settings_values(row(), {"default_provider": "gemini"})
    assert switched["default_model"] == "gemini-1.5-flash"


def test_settings_pair_check_is_provider_scoped() -> None:
    with pytest.raises(AppException):
        settings_values(row(), {"default_provider": "claude", "default_model": "gpt-4o"})


def test_settings_without_provider_skips_pair_check() -> None:
    # A NULL default_provider (reset by key deletion) cannot be pair-checked.
    values = settings_values(row(default_provider=None, default_model=None), {})
    assert values == {}
