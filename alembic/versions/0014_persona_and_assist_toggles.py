"""Persona support and per-feature assist toggles (BE-35).

Revision ID: 0014_persona_and_assist_toggles
Revises: 0013_custom_provider_support

Three independent user preferences on ``user_settings``:

1. ``persona`` — which of the five documented audience profiles the AI
   prompt is composed for (``user-validation-plan.md`` §2). The backend
   only injects persona-specific guidance into the system prompt.
2. ``dwell_tracking_enabled`` — the client-side local dwell-time
   heuristic that feeds proactive suggestions (Feature G). It already
   respects Privacy Mode and the domain blacklist; this toggle gives the
   user a direct on/off switch.
3. ``gaze_assist_enabled`` — reserved for the planned client-side ONNX
   gaze tracking (ADR-18 / GZ-001..009). The setting ships now so the
   rollout later only needs code, not another schema change.

Proactive hints already have their own switch
(``proactive_assistance_enabled``, Feature G), which stays independent
by design: users who find one assist feature annoying can turn off just
that feature.
"""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "0014_persona_and_assist_toggles"
down_revision: Union[str, None] = "0013_custom_provider_support"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PERSONA_CHECK = "user_settings_persona_in_list"


def upgrade() -> None:
    op.add_column(
        "user_settings",
        sa.Column(
            "persona",
            sa.String(20),
            nullable=False,
            server_default="general",
        ),
    )
    op.create_check_constraint(
        PERSONA_CHECK,
        "user_settings",
        "(persona IN ('general', 'student', 'researcher', 'accessibility', 'language_learner'))",
    )
    op.add_column(
        "user_settings",
        sa.Column(
            "dwell_tracking_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )
    op.add_column(
        "user_settings",
        sa.Column(
            "gaze_assist_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("user_settings", "gaze_assist_enabled")
    op.drop_column("user_settings", "dwell_tracking_enabled")
    op.drop_constraint(PERSONA_CHECK, "user_settings", type_="check")
    op.drop_column("user_settings", "persona")
