"""Allow NULL user_settings.default_provider for deleted-key reset (§4.3).

Revision ID: 0004_nullable_default_provider
Revises: 0003_highlight_url_digest
"""

import sqlalchemy as sa

from alembic import op

revision = "0004_nullable_default_provider"
down_revision = "0003_highlight_url_digest"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Permit the NULL reset applied by DELETE /api-keys/{provider} (§4.3)."""
    op.alter_column(
        "user_settings",
        "default_provider",
        existing_type=sa.String(50),
        nullable=True,
    )


def downgrade() -> None:
    """Restore NOT NULL; NULL rows must be repointed at a provider first."""
    op.execute(
        "UPDATE user_settings SET default_provider = 'gemini' "
        "WHERE default_provider IS NULL"
    )
    op.alter_column(
        "user_settings",
        "default_provider",
        existing_type=sa.String(50),
        nullable=False,
    )
