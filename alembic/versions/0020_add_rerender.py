"""Add user_settings.rerender_enabled + rerender_config — pretext Reader overlay (BE-38).

On-demand page re-render built on @chenglou/pretext (ADR-20 GO): the full
pretext parameter surface is exposed verbatim as a JSONB config (owner
decision 18/12 — NOT mapped onto the legacy `accessibility_profile` fields,
which stay untouched). The overlay paints only after the user presses the
on-page Re-render button; `rerender_enabled` gates the button + the Settings
sub-rows.

Revision ID: 0020_add_rerender
Revises: 0019_drop_consent
"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

from alembic import op

revision: str = "0020_add_rerender"
down_revision: Union[str, None] = "0019_drop_consent"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

RERENDER_CONFIG_DEFAULT = (
    '\'{"font_family": "OpenDyslexic", "font_size": 16, "letter_spacing": 0.0, '
    '"line_height": 1.5, "bionic": true, "bionic_ratio": 0.4, '
    '"column_width": 640, "word_break": "normal"}\'::jsonb'
)


def upgrade() -> None:
    """Add the rerender gate + pretext config columns."""
    op.add_column(
        "user_settings",
        sa.Column(
            "rerender_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    op.add_column(
        "user_settings",
        sa.Column(
            "rerender_config",
            JSONB(),
            server_default=sa.text(RERENDER_CONFIG_DEFAULT),
            nullable=False,
        ),
    )


def downgrade() -> None:
    """Drop both columns (config customizations are not recoverable)."""
    op.drop_column("user_settings", "rerender_config")
    op.drop_column("user_settings", "rerender_enabled")
