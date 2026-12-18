"""Drop user_settings.personalization_consent — feature removed (owner decision 18/12).

The consent gated only the optional `insight` field on proactive suggestions
(insight-enriched hints). The feature added no perceivable value for readers,
so the consent flag, the enrichment path and the `/ai/proactive/dismiss`
endpoint are removed together. Dashboard insights (GET /users/me/reading-insights)
are untouched — viewing one's own data never required consent.

Revision ID: 0019_drop_consent
Revises: 0018_usage_hourly
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0019_drop_consent"
down_revision: Union[str, None] = "0018_usage_hourly"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Drop the consent column (reverses migration 0009_add_personalization_consent)."""
    op.drop_column("user_settings", "personalization_consent")


def downgrade() -> None:
    """Restore the column with its original default (data is not recoverable)."""
    op.add_column(
        "user_settings",
        sa.Column(
            "personalization_consent",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
