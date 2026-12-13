"""Add the ui_theme column to user_settings (BE-37).

Revision ID: 0017_add_ui_theme
Revises: 0016_gemini_default_model_3x
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0017_add_ui_theme"
down_revision: Union[str, None] = "0016_gemini_default_model_3x"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the UI theme preference shared by the portal and extension surfaces."""
    op.add_column(
        "user_settings",
        sa.Column(
            "ui_theme",
            sa.String(length=10),
            nullable=False,
            server_default="light",
        ),
    )


def downgrade() -> None:
    """Drop only the UI theme column; other settings are untouched."""
    op.drop_column("user_settings", "ui_theme")
