"""Add the admin_audit_logs table (BE-27, ADR-019/020).

Revision ID: 0011_admin_audit_and_user_search
Revises: 0010_drop_history_bookmark

Spec number 0009_admin_audit_and_user_search was stale: 0009 was taken
by BE-23 and 0010 by BE-26. The revision id is exactly 32 characters to
fit the alembic_version varchar(32).
"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

from alembic import op

revision: str = "0011_admin_audit_and_user_search"
down_revision: Union[str, None] = "0010_drop_history_bookmark"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "admin_audit_logs",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "actor_user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "target_user_id",
            UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("action", sa.String(50), nullable=False),
        sa.Column("details", JSONB(), nullable=False, server_default="{}"),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "idx_admin_audit_actor_created",
        "admin_audit_logs",
        ["actor_user_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "idx_admin_audit_target",
        "admin_audit_logs",
        ["target_user_id"],
    )


def downgrade() -> None:
    op.drop_index("idx_admin_audit_target", table_name="admin_audit_logs")
    op.drop_index("idx_admin_audit_actor_created", table_name="admin_audit_logs")
    op.drop_table("admin_audit_logs")
