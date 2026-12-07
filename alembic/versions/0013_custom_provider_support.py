"""Custom OpenAI-compatible provider support (BE-33).

Revision ID: 0013_custom_provider_support
Revises: 0012_users_pending_email

Two changes unlock "any model" support:
1. ``user_api_keys`` gains ``base_url`` (a user-supplied OpenAI-compatible
   endpoint) and the provider CHECK constraint widens to include ``custom``.
   The base URL is mandatory for ``custom`` keys and must stay NULL for the
   three built-in providers.
2. ``user_settings.default_model`` widens 100 → 200 characters because
   aggregator model identifiers (e.g. ``openrouter/anthropic/claude-...``)
   routinely exceed the old bound.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0013_custom_provider_support"
down_revision: Union[str, None] = "0012_users_pending_email"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_PROVIDER_CHECK = "user_api_keys_provider_check"
NEW_PROVIDER_CHECK = "user_api_keys_provider_in_list"
CUSTOM_BASE_URL_CHECK = "user_api_keys_custom_base_url"


def upgrade() -> None:
    op.add_column(
        "user_api_keys",
        sa.Column("base_url", sa.String(512), nullable=True),
    )
    _replace_provider_check(
        "(provider IN ('openai', 'gemini', 'claude', 'custom'))",
        NEW_PROVIDER_CHECK,
    )
    op.create_check_constraint(
        CUSTOM_BASE_URL_CHECK,
        "user_api_keys",
        "(provider = 'custom' AND base_url IS NOT NULL) OR provider <> 'custom'",
    )
    op.alter_column(
        "user_settings",
        "default_model",
        existing_type=sa.String(100),
        type_=sa.String(200),
    )


def downgrade() -> None:
    op.alter_column(
        "user_settings",
        "default_model",
        existing_type=sa.String(200),
        type_=sa.String(100),
    )
    op.drop_constraint(CUSTOM_BASE_URL_CHECK, "user_api_keys", type_="check")
    _replace_provider_check(
        "(provider IN ('openai', 'gemini', 'claude'))", OLD_PROVIDER_CHECK
    )
    op.drop_column("user_api_keys", "base_url")


def _replace_provider_check(expression: str, name: str) -> None:
    """Swap the provider-membership CHECK constraint whatever its form.

    PostgreSQL named the BE-0001 constraint implicitly
    (``user_api_keys_provider_check``) and normalizes ``IN (...)`` to
    ``= ANY (ARRAY[...])`` in the stored definition, so match any provider
    membership check from the catalog rather than guessing a name or
    literal syntax. The ``base_url`` CHECK is excluded from the match so it
    survives this replacement.
    """
    bind = op.get_bind()
    stale = (
        bind.execute(
            sa.text(
                "SELECT conname FROM pg_constraint "
                "WHERE conrelid = 'user_api_keys'::regclass "
                "AND contype = 'c' "
                "AND pg_get_constraintdef(oid) ILIKE '%provider%' "
                "AND pg_get_constraintdef(oid) NOT ILIKE '%base_url%'"
            )
        )
        .scalars()
        .all()
    )
    for existing in stale:
        op.drop_constraint(existing, "user_api_keys", type_="check")
    op.create_check_constraint(name, "user_api_keys", expression)
