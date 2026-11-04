"""Usuários, chaves de serviço e o autor da decisão em aprovações.

Revision ID: 0002
Revises: 0001
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "opspilot_app"

# Migração é um retrato do passado: os valores ficam aqui, não importados de app.domain.
ROLES = ("operator", "financial_approver", "viewer", "admin")
SERVICE_SCOPES = ("requests:create", "requests:read")


def _timestamp(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


def _uuid_pk() -> sa.Column:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("uuidv7()"),
    )


def _number() -> sa.Column:
    return sa.Column(
        "number",
        sa.BigInteger(),
        sa.Identity(always=False, start=10000),
        nullable=False,
    )


def _code(prefix: str) -> sa.Column:
    return sa.Column(
        "code",
        sa.Text(),
        sa.Computed(f"'{prefix}-' || number::text", persisted=True),
        nullable=False,
    )


def _quoted(values: Sequence[str]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    op.create_table(
        "users",
        _uuid_pk(),
        _number(),
        _code("USU"),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        # op.f(): o nome já está pronto. Ver a nota em 0001_esquema_inicial.py.
        sa.CheckConstraint(f"role IN ({_quoted(ROLES)})", name=op.f("ck_users_role")),
        sa.CheckConstraint("email = lower(email)", name=op.f("ck_users_email_lowercase")),
        sa.UniqueConstraint("number", name="uq_users_number"),
        sa.UniqueConstraint("code", name="uq_users_code"),
        sa.UniqueConstraint("email", name="uq_users_email"),
    )

    op.create_table(
        "api_keys",
        _uuid_pk(),
        _number(),
        _code("CHV"),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("key_hash", sa.String(64), nullable=False),
        sa.Column("key_prefix", sa.String(12), nullable=False),
        sa.Column("scopes", postgresql.ARRAY(sa.String(32)), nullable=False),
        _timestamp("created_at"),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            f"scopes <@ ARRAY[{_quoted(SERVICE_SCOPES)}]::varchar[]",
            name=op.f("ck_api_keys_scopes_allowed"),
        ),
        sa.CheckConstraint("cardinality(scopes) > 0", name=op.f("ck_api_keys_scopes_not_empty")),
        sa.UniqueConstraint("number", name="uq_api_keys_number"),
        sa.UniqueConstraint("code", name="uq_api_keys_code"),
        sa.UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
    )

    op.add_column(
        "approvals",
        sa.Column(
            "decided_by_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", name="fk_approvals_decided_by_id_users", ondelete="RESTRICT"),
        ),
    )
    op.create_check_constraint(
        op.f("ck_approvals_human_decision_has_author"),
        "approvals",
        "status NOT IN ('approved', 'rejected', 'executed') OR decided_by_id IS NOT NULL",
    )

    # users: só leitura. Usuários entram pelo papel dono, em app.db.demo_users, e um defeito
    # na API não consegue criar um administrador nem promover ninguém.
    op.execute(f"GRANT SELECT ON users TO {APP_ROLE}")
    # api_keys: de uma chave existente, a API só altera a revogação. Escopo e hash ficam
    # fora do alcance dela, e não há DELETE: chave revogada continua na lista.
    op.execute(f"GRANT SELECT, INSERT ON api_keys TO {APP_ROLE}")
    op.execute(f"GRANT UPDATE (revoked_at) ON api_keys TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_constraint(op.f("ck_approvals_human_decision_has_author"), "approvals")
    op.drop_column("approvals", "decided_by_id")
    op.drop_table("api_keys")
    op.drop_table("users")
