"""Add the personalization_consent column to user_settings (BE-23, ADR-017).

Revision ID: 0009_add_personalization_consent
Revises: 0008_quiz_history
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0009_add_personalization_consent"
down_revision: Union[str, None] = "0008_quiz_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add the opt-in consent flag; existing rows default to no consent."""
    op.add_column(
        "user_settings",
        sa.Column(
            "personalization_consent",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    """Drop only the consent column; stored data of every kind is untouched."""
    op.drop_column("user_settings", "personalization_consent")
