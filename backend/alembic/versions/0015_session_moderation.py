"""Состояние модерации для веб-сессий и Telegram."""

import sqlalchemy as sa
from alembic import op

revision = "0015_session_moderation"
down_revision = "0014_drop_external_data"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("moderation_score", "moderation_epoch"):
        op.add_column("agent_sessions", sa.Column(name, sa.Integer(), nullable=False, server_default="0"))
    op.add_column("agent_sessions", sa.Column(
        "moderation_warned", sa.Boolean(), nullable=False, server_default=sa.false()
    ))


def downgrade() -> None:
    for name in ("moderation_warned", "moderation_epoch", "moderation_score"):
        op.drop_column("agent_sessions", name)
