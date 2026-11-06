"""Base de conhecimento: a extensão do pgvector e os trechos dos documentos.

Revision ID: 0004
Revises: 0003
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "opspilot_app"


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table(
        "knowledge_chunks",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("uuidv7()"),
        ),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.String(128), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_knowledge_chunks")),
        sa.UniqueConstraint("source", name=op.f("uq_knowledge_chunks_source")),
    )
    op.execute("ALTER TABLE knowledge_chunks ADD COLUMN embedding vector(1024) NOT NULL")
    # Sem índice vetorial, de propósito. A base tem dezenas de linhas: a varredura exata é rápida e
    # não erra, enquanto HNSW e IVFFlat trocam precisão por velocidade, o que aqui não traz ganho.

    # Só leitura: um agente comprometido não tem como plantar um documento.
    op.execute(f"GRANT SELECT ON knowledge_chunks TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("knowledge_chunks")
    op.execute("DROP EXTENSION IF EXISTS vector")
