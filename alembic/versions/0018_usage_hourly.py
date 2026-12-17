"""Add the usage_hourly table for the dashboard's last-24-hours AI usage chart.

Revision ID: 0018_usage_hourly
Revises: 0017_add_ui_theme
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0018_usage_hourly"
down_revision: Union[str, None] = "0017_add_ui_theme"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Create usage_hourly — the hourly twin of usage_daily (pure counters)."""
    op.create_table(
        "usage_hourly",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("bucket_hour", sa.DateTime(timezone=True), nullable=False),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("model", sa.String(length=100), nullable=False),
        sa.Column("request_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("input_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("output_tokens", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id", "bucket_hour", "provider", "model", name="uq_usage_hourly"
        ),
    )
    op.create_index(
        "ix_usage_hourly_user_bucket",
        "usage_hourly",
        ["user_id", "bucket_hour"],
    )


def downgrade() -> None:
    """Drop the hourly table; the daily aggregates are untouched."""
    op.drop_index("ix_usage_hourly_user_bucket", table_name="usage_hourly")
    op.drop_table("usage_hourly")
