"""Add quiz history columns and the score statistics index (BE-22).

Revision ID: 0008_quiz_history
Revises: 0007_add_ui_language
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0008_quiz_history"
down_revision: Union[str, None] = "0007_add_ui_language"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add history metadata and the score aggregate index; payload stays derived."""
    op.add_column(
        "quiz_records",
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "quiz_records",
        sa.Column("page_title", sa.String(length=500), nullable=True),
    )
    op.create_index(
        "idx_quiz_records_user_score",
        "quiz_records",
        ["user_id", "score"],
    )


def downgrade() -> None:
    """Drop only the history metadata and index; grading behavior is untouched."""
    op.drop_index("idx_quiz_records_user_score", table_name="quiz_records")
    op.drop_column("quiz_records", "page_title")
    op.drop_column("quiz_records", "submitted_at")
