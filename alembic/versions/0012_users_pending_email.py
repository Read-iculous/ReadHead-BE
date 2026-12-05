"""Add users.pending_email for the email-change grace period (BE-19 §3.5).

Revision ID: 0012_users_pending_email
Revises: 0011_admin_audit_and_user_search

The OLD email remains the login identity while a change is in flight;
users.pending_email holds the NEW address, and
email_verification_tokens.pending_email records which pending address each
link was issued for (superseded links become inert, auth-flow §2.11).
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0012_users_pending_email"
down_revision: Union[str, None] = "0011_admin_audit_and_user_search"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("pending_email", sa.String(255), nullable=True),
    )
    op.add_column(
        "email_verification_tokens",
        sa.Column("pending_email", sa.String(255), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("email_verification_tokens", "pending_email")
    op.drop_column("users", "pending_email")
