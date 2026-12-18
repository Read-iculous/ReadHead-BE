"""Versioned user preferences, accessibility and privacy policy."""

from uuid import UUID

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Identity, Updated

ACCESSIBILITY = dict(
    dyslexia_font=False,
    font_size_delta=0,
    line_spacing=1.5,
    bionic_reading=False,
    high_contrast=False,
)

# BE-38: pretext Reader overlay — on-demand page re-render (owner decision
# 18/12: the full @chenglou/pretext parameter surface is exposed verbatim,
# NOT mapped onto the legacy `accessibility_profile` fields). The overlay
# only paints when the user presses the on-page Re-render button.
RERENDER_CONFIG = dict(
    font_family="OpenDyslexic",  # "OpenDyslexic" | "system_sans" | "system_serif"
    font_size=16,  # px, 12..28
    letter_spacing=0.0,  # CSS px, -0.5..4
    line_height=1.5,  # multiplier, design-system presets 1.5/1.75/2.0
    bionic=True,  # bold-prefix bionic reading (rich-inline path)
    bionic_ratio=0.4,  # bold prefix ratio, 0.1..0.6
    column_width=640,  # px, 320..800 — pretext `maxWidth`
    word_break="normal",  # "normal" | "keep-all"
)


class UserSetting(Identity, Updated, Base):
    """One settings record per user."""

    __tablename__ = "user_settings"
    __table_args__ = (
        Index(
            "idx_user_settings_blacklisted_domains",
            "blacklisted_domains",
            postgresql_using="gin",
        ),
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), unique=True
    )
    default_provider: Mapped[str | None] = mapped_column(
        String(50), default="gemini", server_default="gemini"
    )
    default_model: Mapped[str] = mapped_column(
        String(200), default="gemini-3.5-flash-lite", server_default="gemini-3.5-flash-lite"
    )
    target_language: Mapped[str] = mapped_column(
        String(10), default="vi", server_default="vi"
    )
    ui_language: Mapped[str] = mapped_column(
        String(10), default="vi", server_default="vi"
    )
    # BE-37: UI theme ("light"/"dark") shared by portal + extension surfaces.
    ui_theme: Mapped[str] = mapped_column(
        String(10), default="light", server_default="light"
    )
    explanation_level: Mapped[str] = mapped_column(
        String(20), default="standard", server_default="standard"
    )
    accessibility_profile: Mapped[dict] = mapped_column(
        JSONB,
        default=lambda: dict(ACCESSIBILITY),
        server_default=text(
            '\'{"dyslexia_font": false, "font_size_delta": 0, "line_spacing": 1.5, "bionic_reading": false, "high_contrast": false}\'::jsonb'
        ),
    )
    proactive_assistance_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    proactive_sensitivity: Mapped[str] = mapped_column(
        String(20), default="medium", server_default="medium"
    )
    data_protection_mode: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    privacy_mode_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    # BE-35: audience persona steering the AI prompt composition.
    persona: Mapped[str] = mapped_column(
        String(20), default="general", server_default="general"
    )
    # BE-35: per-feature assist toggles (independent by design).
    dwell_tracking_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    gaze_assist_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    # BE-36: extension chat surface presentation (Spec v2 / GAP-08).
    presentation_mode: Mapped[str] = mapped_column(
        String(20), default="bubble", server_default="bubble"
    )
    # BE-36: automatic quiz generation during reading (opt-in by design).
    auto_quiz_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    # Per-feature assist toggle (BE-35 tradition): opt-out for the FE-13
    # bottom-of-article quiz completion prompt. Independent of
    # `proactive_assistance_enabled` in the data model — the FE Settings UI
    # nests it as a sub-row, but the backend never cross-gates the two.
    quiz_prompt_enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true")
    )
    # BE-38: pretext Reader overlay (on-demand, per-page activation).
    rerender_enabled: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false")
    )
    rerender_config: Mapped[dict] = mapped_column(
        JSONB,
        default=lambda: dict(RERENDER_CONFIG),
        server_default=text(
            '\'{"font_family": "OpenDyslexic", "font_size": 16, "letter_spacing": 0.0, '
            '"line_height": 1.5, "bionic": true, "bionic_ratio": 0.4, '
            '"column_width": 640, "word_break": "normal"}\'::jsonb'
        ),
    )
    blacklisted_domains: Mapped[list] = mapped_column(
        JSONB, default=list, server_default=text("'[]'::jsonb")
    )
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
