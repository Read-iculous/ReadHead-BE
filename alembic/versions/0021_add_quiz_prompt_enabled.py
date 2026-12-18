"""Add ``quiz_prompt_enabled`` to ``user_settings`` (FE-13 sub-toggle).

Revision ID: 0021_add_quiz_prompt_enabled
Revises: 0020_add_rerender

A dedicated opt-out for the bottom-of-article quiz completion prompt
(FE-13 "Bạn đã đọc gần hết bài — kiểm tra mức độ hiểu bài?"). It is a
per-feature assist toggle in the BE-35 tradition: INDEPENDENT of
``proactive_assistance_enabled`` in the data model (each assist feature
has its own switch), defaulting to ``true`` so existing users keep the
prompt. The FE additionally treats it as a sub-setting of the proactive
master toggle in the Settings UI (locked while the parent is off), but
the backend never cross-gates the two.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0021_add_quiz_prompt_enabled"
down_revision: Union[str, None] = "0020_add_rerender"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "user_settings",
        sa.Column(
            "quiz_prompt_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    op.drop_column("user_settings", "quiz_prompt_enabled")
