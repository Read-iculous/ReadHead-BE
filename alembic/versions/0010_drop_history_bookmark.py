"""Drop the unused is_bookmarked column from reading_history (BE-26).

Revision ID: 0010_drop_history_bookmark
Revises: 0009_add_personalization_consent
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0010_drop_history_bookmark"
down_revision: Union[str, None] = "0009_add_personalization_consent"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_column("reading_history", "is_bookmarked")


def downgrade() -> None:
    op.add_column(
        "reading_history",
        sa.Column("is_bookmarked", sa.Boolean(), nullable=False, server_default="false"),
    )
