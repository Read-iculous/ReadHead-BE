"""Add the ``system_feedback`` table (F-FDBK — portal account-page feedback
channel, admin-reviewed).

Revision ID: 0022_add_system_feedback
Revises: 0021_add_quiz_prompt_enabled
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0022_add_system_feedback"
down_revision: Union[str, None] = "0021_add_quiz_prompt_enabled"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "system_feedback",
        sa.Column("id", sa.dialects.postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("category", sa.String(20), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("page_url", sa.Text(), nullable=True),
        sa.Column("status", sa.String(10), nullable=False, server_default="open"),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_system_feedback_created_at", "system_feedback", ["created_at"]
    )
    op.create_index("ix_system_feedback_user_id", "system_feedback", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_system_feedback_user_id", table_name="system_feedback")
    op.drop_index("ix_system_feedback_created_at", table_name="system_feedback")
    op.drop_table("system_feedback")
