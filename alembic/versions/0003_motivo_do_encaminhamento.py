"""Motivo do encaminhamento, para quem recebe o caso saber por que ele chegou.

Revision ID: 0003
Revises: 0002
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Sem GRANT novo: `opspilot_app` já tem UPDATE na tabela `requests` inteira.
    op.add_column("requests", sa.Column("escalation_reason", sa.String(500)))


def downgrade() -> None:
    op.drop_column("requests", "escalation_reason")
