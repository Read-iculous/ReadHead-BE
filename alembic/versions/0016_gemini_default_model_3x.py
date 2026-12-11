"""Gemini default model moves to the 3.x family (model refresh 2026-12).

Revision ID: 0016_gemini_default_model_3x
Revises: 0015_spec_v2_settings_fields

Google no longer grants Gemini 1.x/2.x models to new accounts (the 2.5
family answers ``404 ... no longer available to new users``), so the
shipped ``user_settings.default_model`` column default
``gemini-1.5-flash`` rejects every fresh BYOK user's very first request.

1. The column ``server_default`` moves to ``gemini-3.5-flash-lite``
   (verified servable against the real Generative Language API).
2. Existing rows still carrying the retired ``gemini-1.5-flash`` default
   are migrated to the new one; rows holding any other model are left
   untouched (BE-33: any model name is a legitimate user choice).
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0016_gemini_default_model_3x"
down_revision: Union[str, None] = "0015_spec_v2_settings_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OLD_DEFAULT = "gemini-1.5-flash"
NEW_DEFAULT = "gemini-3.5-flash-lite"


def upgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE user_settings SET default_model = :new "
            "WHERE default_model = :old"
        ).bindparams(old=OLD_DEFAULT, new=NEW_DEFAULT),
    )
    op.alter_column(
        "user_settings",
        "default_model",
        existing_type=sa.String(200),
        server_default=NEW_DEFAULT,
    )


def downgrade() -> None:
    op.alter_column(
        "user_settings",
        "default_model",
        existing_type=sa.String(200),
        server_default=OLD_DEFAULT,
    )
    op.execute(
        sa.text(
            "UPDATE user_settings SET default_model = :old "
            "WHERE default_model = :new"
        ).bindparams(old=OLD_DEFAULT, new=NEW_DEFAULT),
    )
