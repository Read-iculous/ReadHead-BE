"""Preferences, accessibility and account lifecycle input."""

import re
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator

from app.core.privacy.domain_filter import normalize_domain
from app.schemas.common import (
    PostgresText,
    Provider,
    RequestModel,
    normalize_email,
    validate_bcrypt_password,
)

UI_LANGUAGES = ("vi", "en")
TARGET_LANGUAGES = ("vi", "en", "ja", "zh", "ko", "fr", "de", "es")
UiLanguage = Literal["vi", "en"]
# BE-37: UI theme shared by portal + extension surfaces (F16-C2).
UI_THEMES = ("light", "dark")
UiTheme = Literal["light", "dark"]
TargetLanguage = Literal["vi", "en", "ja", "zh", "ko", "fr", "de", "es"]


class AccessibilityProfileSchema(RequestModel):
    """Supported page accessibility preferences."""

    dyslexia_font: bool = False
    font_size_delta: int = Field(0, ge=-8, le=24)
    line_spacing: float = Field(1.5, ge=1, le=3)
    bionic_reading: bool = False
    high_contrast: bool = False


class RerenderConfigSchema(RequestModel):
    """BE-38: full @chenglou/pretext parameter surface for the Reader overlay.

    Exposed verbatim (owner decision 18/12) — not mapped onto the legacy
    `accessibility_profile` fields. Bounds mirror the Settings UI controls;
    `whiteSpace` stays pinned to `'normal'` in the overlay (web paragraphs).
    """

    font_family: Literal["OpenDyslexic", "system_sans", "system_serif"] = "OpenDyslexic"
    font_size: int = Field(16, ge=12, le=28)
    letter_spacing: float = Field(0.0, ge=-0.5, le=4)
    line_height: float = Field(1.5, ge=1, le=3)
    bionic: bool = True
    bionic_ratio: float = Field(0.4, ge=0.1, le=0.6)
    column_width: int = Field(640, ge=320, le=800)
    word_break: Literal["normal", "keep-all"] = "normal"


class UserSettingUpdateRequest(RequestModel):
    """Partial settings mutation requiring the client's base version."""

    version: int = Field(ge=1)
    default_provider: Provider | None = None
    default_model: PostgresText | None = Field(None, min_length=1, max_length=200)
    target_language: TargetLanguage | None = None
    ui_language: UiLanguage | None = None
    ui_theme: UiTheme | None = None
    explanation_level: Literal["simple", "standard", "expert"] | None = None
    accessibility_profile: AccessibilityProfileSchema | None = None
    proactive_assistance_enabled: bool | None = None
    proactive_sensitivity: Literal["low", "medium", "high"] | None = None
    data_protection_mode: bool | None = None
    privacy_mode_enabled: bool | None = None
    # BE-35: audience persona + per-feature assist toggles.
    persona: Literal[
        "general", "student", "researcher", "accessibility", "language_learner"
    ] | None = None
    dwell_tracking_enabled: bool | None = None
    gaze_assist_enabled: bool | None = None
    # BE-36: Spec v2 chat-surface presentation + auto-quiz opt-in.
    presentation_mode: Literal["bubble", "side_panel"] | None = None
    auto_quiz_enabled: bool | None = None
    # Per-feature assist toggle: FE-13 quiz completion prompt opt-out.
    quiz_prompt_enabled: bool | None = None
    # BE-38: pretext Reader overlay (on-demand page re-render).
    rerender_enabled: bool | None = None
    rerender_config: RerenderConfigSchema | None = None
    blacklisted_domains: list[PostgresText] | None = Field(None, max_length=100)

    @model_validator(mode="after")
    def reject_nulls(self) -> "UserSettingUpdateRequest":
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Settings fields cannot be null")
        return self

    @field_validator("blacklisted_domains")
    @classmethod
    def valid_domains(cls, values: list[str] | None) -> list[str] | None:
        if values is not None and any(
            not v or len(v) > 255 or "/" in v or ":" in v for v in values
        ):
            raise ValueError("Use hostname patterns, not URLs")
        return [normalize_domain(v) for v in values] if values is not None else None


class AccountDeleteRequest(RequestModel):
    """Explicit, authenticated account deletion confirmation."""

    confirmation: Literal["DELETE_ACCOUNT"]
    password: SecretStr | None = Field(None, min_length=1, max_length=72)

    @field_validator("password")
    @classmethod
    def password_bytes(cls, value: SecretStr | None) -> SecretStr | None:
        """Bound confirmation before bcrypt can truncate or reject oversized input."""
        return validate_bcrypt_password(value) if value is not None else None


class UserUpdateRequest(RequestModel):
    """Partial profile update; email change requires current_password (§3.5)."""

    full_name: PostgresText | None = Field(None, min_length=1, max_length=150)
    email: PostgresText | None = Field(None, max_length=255)
    current_password: SecretStr | None = Field(None, min_length=1, max_length=72)

    @field_validator("email")
    @classmethod
    def normalized_email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = normalize_email(value)
        if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value):
            raise ValueError("Invalid email address")
        return value

    @field_validator("current_password")
    @classmethod
    def password_bytes(cls, value: SecretStr | None) -> SecretStr | None:
        """Bound confirmation before bcrypt can truncate or reject oversized input."""
        return validate_bcrypt_password(value) if value is not None else None

    @model_validator(mode="after")
    def reject_nulls(self) -> "UserUpdateRequest":
        if any(getattr(self, key) is None for key in self.model_fields_set):
            raise ValueError("Profile fields cannot be null")
        return self


class PasswordChangeRequest(RequestModel):
    """Change-password request; new_password follows the registration rule (§3.9).

    `current_password` is required only when the account already HAS a
    password. OAuth-only accounts (dual-auth, BE-29) omit it to set a
    first-time password - the service enforces the conditional rule.
    """

    current_password: SecretStr | None = Field(None, min_length=1, max_length=72)
    new_password: SecretStr = Field(min_length=8, max_length=72)

    @field_validator("current_password", "new_password")
    @classmethod
    def password_bytes(cls, value: SecretStr) -> SecretStr:
        """Bound both secrets before bcrypt can truncate or reject oversized input."""
        return validate_bcrypt_password(value)
