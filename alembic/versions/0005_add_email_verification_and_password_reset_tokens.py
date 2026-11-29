"""Add hashed-at-rest single-use token tables for email verification and password reset (BE-19).

Revision ID: 0005_add_email_verification_and_password_reset_tokens
Revises: 0004_nullable_default_provider
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0005_email_verification_tokens"
down_revision: Union[str, None] = "0004_nullable_default_provider"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _token_args() -> tuple:
    """Shared single-use token table shape (schema §2.13/§2.14)."""
    return (
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.String(length=255), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("token_hash"),
    )


def upgrade() -> None:
    """Create the verification and reset token stores (hashes only)."""
    for name, user_index, hash_index in (
        (
            "email_verification_tokens",
            "idx_email_verification_tokens_user",
            "idx_email_verification_tokens_hash",
        ),
        (
            "password_reset_tokens",
            "idx_password_reset_tokens_user",
            "idx_password_reset_tokens_hash",
        ),
    ):
        op.create_table(name, *_token_args())
        op.create_index(user_index, name, ["user_id"])
        op.create_index(hash_index, name, ["token_hash"], unique=True)


def downgrade() -> None:
    """Drop only the created token tables; verified users are unaffected."""
    for name, user_index, hash_index in (
        (
            "password_reset_tokens",
            "idx_password_reset_tokens_hash",
            "idx_password_reset_tokens_user",
        ),
        (
            "email_verification_tokens",
            "idx_email_verification_tokens_hash",
            "idx_email_verification_tokens_user",
        ),
    ):
        op.drop_index(hash_index, table_name=name)
        op.drop_index(user_index, table_name=name)
        op.drop_table(name)
