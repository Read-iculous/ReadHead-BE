"""Add the ui_language column to user_settings (BE-21).

Revision ID: 0007_add_ui_language
Revises: 0006_add_usage_daily
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0007_add_ui_language"
down_revision: Union[str, None] = "0006_add_usage_daily"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the extension UI language, separate from the translation target."""
    op.add_column(
        "user_settings",
        sa.Column(
            "ui_language",
            sa.String(length=10),
            nullable=False,
            server_default="vi",
        ),
    )


def downgrade() -> None:
    """Drop only the UI language column; translation settings are untouched."""
    op.drop_column("user_settings", "ui_language")
