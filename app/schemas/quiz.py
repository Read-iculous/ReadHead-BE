"""Source-grounded comprehension quiz input and model output."""

from pydantic import Field, StrictInt, field_validator

from app.schemas.common import (
    PageSource,
    PostgresText,
    Provider,
    RequestModel,
    utf8,
)


class QuizGenerateRequest(PageSource):
    """Create a source-grounded quiz with hidden answer keys.

    `provider`/`model` are OPTIONAL per-request overrides mirroring the chat
    turn contract: the Side Panel's ModelSelector selection travels with the
    generate call, while absent fields (content-script triggers: the
    end-of-article chip, dwell auto-gen) keep the account default.
    """

    page_text: str = Field(min_length=1)
    page_title: PostgresText | None = Field(None, min_length=1, max_length=500)
    bypass_protection: bool = False
    provider: Provider | None = None
    model: PostgresText | None = Field(None, min_length=1, max_length=200)

    @field_validator("page_text")
    @classmethod
    def source_limit(cls, value: str) -> str:
        return utf8(value, 102400)


class QuizSubmitRequest(RequestModel):
    """One option index per generated question ID."""

    answers: dict[str, StrictInt] = Field(min_length=1, max_length=5)


class GeneratedQuestion(RequestModel):
    """Validated server-only model output before answer redaction."""

    question_id: int = Field(strict=True, ge=1, le=5)
    question_text: PostgresText = Field(min_length=1, max_length=2000)
    options: list[PostgresText] = Field(min_length=4, max_length=4)
    correct_option: int = Field(strict=True, ge=0, le=3)
    explanation: PostgresText = Field(min_length=1, max_length=4000)


class GeneratedQuiz(RequestModel):
    """Strict generated quiz structure."""

    questions: list[GeneratedQuestion] = Field(min_length=3, max_length=5)
