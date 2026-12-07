"""Spec v2 settings fields on ``user_settings`` (BE-36, FE GAP-08).

Revision ID: 0015_spec_v2_settings_fields
Revises: 0014_persona_and_assist_toggles

Two independent user preferences from the FE Spec v2 ("Kiểu trình bày
extension" + "Auto-gen quiz") that the extension can no longer keep
device-local once the FE settings schema rejects unknown fields
(``extra="forbid"`` via the shared base config):

1. ``presentation_mode`` — which surface hosts the extension chat:
   the in-page floating bubble (default) or the Chrome side panel.
2. ``auto_quiz_enabled`` — automatic quiz generation during reading.
   The FE keeps it opt-in, so the backend default is ``false``.

Both columns are NOT NULL with server defaults so existing rows are
backfilled on upgrade, mirroring the BE-35 migration pattern.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0015_spec_v2_settings_fields"
down_revision: Union[str, None] = "0014_persona_and_assist_toggles"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PRESENTATION_MODE_CHECK = "user_settings_presentation_mode_in_list"


def upgrade() -> None:
    op.add_column(
        "user_settings",
        sa.Column(
            "presentation_mode",
            sa.String(20),
            nullable=False,
            server_default="bubble",
        ),
    )
    op.create_check_constraint(
        PRESENTATION_MODE_CHECK,
        "user_settings",
        "(presentation_mode IN ('bubble', 'side_panel'))",
    )
    op.add_column(
        "user_settings",
        sa.Column(
            "auto_quiz_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("user_settings", "auto_quiz_enabled")
    op.drop_constraint(PRESENTATION_MODE_CHECK, "user_settings", type_="check")
    op.drop_column("user_settings", "presentation_mode")
