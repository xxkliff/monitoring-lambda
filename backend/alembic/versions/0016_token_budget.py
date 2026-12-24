"""Суммарный расход токенов Hermes по диалогам."""

import sqlalchemy as sa
from alembic import op

revision = "0016_token_budget"
down_revision = "0015_session_moderation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_sessions", sa.Column(
        "total_tokens", sa.BigInteger(), nullable=False, server_default="0"
    ))


def downgrade() -> None:
    op.drop_column("agent_sessions", "total_tokens")
