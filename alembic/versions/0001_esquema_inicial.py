"""Esquema inicial, papel da aplicação e auditoria imutável.

Revision ID: 0001
Revises:
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "opspilot_app"

# Migração é um retrato do passado: os valores ficam aqui, não importados de app.domain.
DEPARTMENTS = {
    "financial": "Financeiro",
    "technical": "Técnico",
    "registration": "Cadastro",
    "administrative": "Administrativo",
}

# A aplicação só recebe o que usa, e nunca DELETE nem TRUNCATE. Leitura apenas em clientes
# e faturas: a alteração financeira entra na etapa 9, com o executor de aprovações.
GRANTS = {
    "departments": "SELECT",
    "customers": "SELECT",
    "invoices": "SELECT",
    "requests": "SELECT, INSERT, UPDATE",
    "tickets": "SELECT, INSERT, UPDATE",
    "agent_runs": "SELECT, INSERT, UPDATE",
    "agent_steps": "SELECT, INSERT",
    "approvals": "SELECT, INSERT, UPDATE",
    "action_history": "SELECT, INSERT",
}
APPEND_ONLY = ("agent_steps", "action_history")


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


def _timestamp(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


def _optional_timestamp(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True))


def _fk(name: str, target: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(
        name,
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey(target, ondelete="RESTRICT"),
        nullable=nullable,
    )


def _enum(name: str, *, nullable: bool = False, default: str | None = None) -> sa.Column:
    return sa.Column(
        name,
        sa.String(32),
        nullable=nullable,
        # nosemgrep: avoid-sqlalchemy-text - `default` vem só das constantes desta migração
        server_default=sa.text(f"'{default}'") if default else None,
    )


# op.f(): o nome já está pronto. Sem isto, o Alembic aplica a convenção de novo, e sai
# "ck_departments_ck_departments_code". Nada falha, e o `alembic check` não percebe.
def _in(table: str, column: str, *values: str) -> sa.CheckConstraint:
    allowed = ", ".join(f"'{value}'" for value in values)
    return sa.CheckConstraint(f"{column} IN ({allowed})", name=op.f(f"ck_{table}_{column}"))


def _create_identity_constraints(table: str) -> tuple[sa.UniqueConstraint, sa.UniqueConstraint]:
    return (
        sa.UniqueConstraint("number", name=f"uq_{table}_number"),
        sa.UniqueConstraint("code", name=f"uq_{table}_code"),
    )


def upgrade() -> None:
    op.create_table(
        "departments",
        _uuid_pk(),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        _timestamp("created_at"),
        _in("departments", "code", *DEPARTMENTS),
        sa.UniqueConstraint("code", name="uq_departments_code"),
    )
    departments = sa.table("departments", sa.column("code"), sa.column("name"))
    op.bulk_insert(departments, [{"code": c, "name": n} for c, n in DEPARTMENTS.items()])

    op.create_table(
        "customers",
        _uuid_pk(),
        _number(),
        _code("CLI"),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("contact_name", sa.String(120), nullable=False),
        sa.Column("contact_email", sa.String(254), nullable=False),
        sa.Column("contact_phone", sa.String(32), nullable=False),
        _enum("status", default="active"),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        _in("customers", "status", "active", "inactive"),
        *_create_identity_constraints("customers"),
    )

    op.create_table(
        "invoices",
        _uuid_pk(),
        _number(),
        _code("FAT"),
        _fk("customer_id", "customers.id"),
        sa.Column("description", sa.String(200), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        _enum("status", default="pending"),
        sa.Column("due_date", sa.Date(), nullable=False),
        _optional_timestamp("paid_at"),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        _in("invoices", "status", "pending", "paid", "cancelled"),
        sa.CheckConstraint("amount > 0", name=op.f("ck_invoices_amount_positive")),
        sa.CheckConstraint(
            "(status = 'paid') = (paid_at IS NOT NULL)", name=op.f("ck_invoices_paid_has_date")
        ),
        *_create_identity_constraints("invoices"),
    )
    op.create_index("ix_invoices_customer_id", "invoices", ["customer_id"])

    op.create_table(
        "requests",
        _uuid_pk(),
        _number(),
        _code("SOL"),
        _fk("customer_id", "customers.id"),
        _enum("channel"),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        _enum("status", default="received"),
        _enum("category", nullable=True),
        _enum("urgency", nullable=True),
        _fk("department_id", "departments.id", nullable=True),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        _in("requests", "channel", "api", "n8n", "dashboard"),
        _in(
            "requests",
            "status",
            "received",
            "processing",
            "resolved",
            "awaiting_info",
            "escalated",
            "awaiting_approval",
            "blocked",
            "failed",
        ),
        _in(
            "requests",
            "category",
            "financial",
            "billing",
            "registration",
            "technical_support",
            "administrative",
            "other",
        ),
        _in("requests", "urgency", "low", "medium", "high"),
        sa.CheckConstraint(
            "char_length(message) BETWEEN 1 AND 4000", name=op.f("ck_requests_message_length")
        ),
        sa.UniqueConstraint(
            "customer_id", "idempotency_key", name="uq_requests_customer_id_idempotency_key"
        ),
        *_create_identity_constraints("requests"),
    )
    op.create_index("ix_requests_customer_id", "requests", ["customer_id"])
    op.create_index("ix_requests_status", "requests", ["status"])

    op.create_table(
        "tickets",
        _uuid_pk(),
        _number(),
        _code("CH"),
        _fk("customer_id", "customers.id"),
        _fk("request_id", "requests.id", nullable=True),
        _fk("department_id", "departments.id"),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        _enum("status", default="open"),
        _enum("priority", default="medium"),
        sa.Column("dedupe_key", sa.String(128)),
        _optional_timestamp("expected_at"),
        _optional_timestamp("resolved_at"),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        _in("tickets", "status", "open", "in_progress", "waiting_customer", "resolved", "closed"),
        _in("tickets", "priority", "low", "medium", "high"),
        sa.CheckConstraint(
            "status NOT IN ('resolved', 'closed') OR resolved_at IS NOT NULL",
            name=op.f("ck_tickets_finished_has_date"),
        ),
        sa.UniqueConstraint("dedupe_key", name="uq_tickets_dedupe_key"),
        *_create_identity_constraints("tickets"),
    )
    op.create_index("ix_tickets_customer_id", "tickets", ["customer_id"])
    op.create_index("ix_tickets_request_id", "tickets", ["request_id"])

    op.create_table(
        "agent_runs",
        _uuid_pk(),
        _fk("request_id", "requests.id"),
        _enum("status", default="queued"),
        _enum("outcome", nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        _timestamp("available_at"),
        _optional_timestamp("locked_until"),
        sa.Column("model", sa.String(80)),
        sa.Column("prompt_version", sa.String(32)),
        sa.Column("input_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("output_tokens", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("error_code", sa.String(64)),
        _optional_timestamp("started_at"),
        _optional_timestamp("finished_at"),
        _timestamp("created_at"),
        _in("agent_runs", "status", "queued", "running", "completed", "failed"),
        _in(
            "agent_runs",
            "outcome",
            "resolved",
            "awaiting_info",
            "escalated",
            "awaiting_approval",
            "blocked",
        ),
        sa.CheckConstraint(
            "(status = 'completed') = (outcome IS NOT NULL)",
            name=op.f("ck_agent_runs_outcome_matches"),
        ),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_agent_runs_attempts_not_negative")),
    )
    # Predicados literais, sem parâmetro. Ver a nota em app/db/models.py.
    op.create_index(
        "uq_agent_runs_active_request",
        "agent_runs",
        ["request_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )
    op.create_index(
        "ix_agent_runs_queue",
        "agent_runs",
        ["available_at"],
        postgresql_where=sa.text("status = 'queued'"),
    )

    op.create_table(
        "agent_steps",
        _uuid_pk(),
        _fk("run_id", "agent_runs.id"),
        sa.Column("sequence", sa.Integer(), nullable=False),
        _enum("kind"),
        sa.Column("tool_name", sa.String(64)),
        sa.Column(
            "input", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("output", postgresql.JSONB()),
        _enum("policy_decision", nullable=True),
        _enum("status"),
        sa.Column("error_code", sa.String(64)),
        sa.Column("duration_ms", sa.Integer()),
        _timestamp("created_at"),
        _in("agent_steps", "kind", "classification", "tool_call", "decision"),
        _in("agent_steps", "policy_decision", "allow", "deny", "require_approval"),
        _in("agent_steps", "status", "ok", "denied", "error"),
        sa.UniqueConstraint("run_id", "sequence", name="uq_agent_steps_run_id_sequence"),
    )

    op.create_table(
        "approvals",
        _uuid_pk(),
        _number(),
        _code("APR"),
        _fk("request_id", "requests.id"),
        _fk("run_id", "agent_runs.id"),
        _fk("invoice_id", "invoices.id", nullable=True),
        _enum("action"),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("payload_hash", sa.String(64), nullable=False),
        _enum("status", default="pending"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        _optional_timestamp("decided_at"),
        sa.Column("decision_note", sa.Text()),
        _optional_timestamp("executed_at"),
        _timestamp("created_at"),
        _in("approvals", "action", "manual_settlement", "refund", "amount_adjustment"),
        _in("approvals", "status", "pending", "approved", "rejected", "expired", "executed"),
        sa.CheckConstraint(
            "(status = 'pending') = (decided_at IS NULL)",
            name=op.f("ck_approvals_decided_has_date"),
        ),
        sa.CheckConstraint(
            "(status = 'executed') = (executed_at IS NOT NULL)",
            name=op.f("ck_approvals_executed_date"),
        ),
        *_create_identity_constraints("approvals"),
    )
    op.create_index("ix_approvals_invoice_id", "approvals", ["invoice_id"])
    op.create_index("ix_approvals_status", "approvals", ["status"])
    op.create_index(
        "uq_approvals_pending_action",
        "approvals",
        ["request_id", "payload_hash"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "action_history",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        _timestamp("occurred_at"),
        _enum("actor_type"),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("entity_type", sa.String(64), nullable=False),
        sa.Column("entity_id", sa.String(64), nullable=False),
        _fk("request_id", "requests.id", nullable=True),
        _fk("run_id", "agent_runs.id", nullable=True),
        sa.Column(
            "details", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        _in("action_history", "actor_type", "agent", "user", "service", "system"),
    )
    op.create_index("ix_action_history_request_id", "action_history", ["request_id"])

    # A trilha só cresce. O gatilho vale até para o dono das tabelas, que tem todos os
    # privilégios; só um superusuário conseguiria desligá-lo.
    op.execute(
        """
        CREATE FUNCTION reject_change_to_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION '% é somente inclusão: % recusado', TG_TABLE_NAME, TG_OP
                USING ERRCODE = 'restrict_violation';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    for table in APPEND_ONLY:
        op.execute(
            f"""
            CREATE TRIGGER {table}_append_only_rows BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW EXECUTE FUNCTION reject_change_to_append_only()
            """
        )
        op.execute(
            f"""
            CREATE TRIGGER {table}_append_only_truncate BEFORE TRUNCATE ON {table}
            FOR EACH STATEMENT EXECUTE FUNCTION reject_change_to_append_only()
            """
        )

    # O papel é criado sem login: a senha não pode ficar numa migração versionada.
    op.execute(
        f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{APP_ROLE}') THEN
                CREATE ROLE {APP_ROLE} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
            END IF;
        END
        $$
        """
    )
    for table, privileges in GRANTS.items():
        op.execute(f"GRANT {privileges} ON {table} TO {APP_ROLE}")


def downgrade() -> None:
    for table in (
        "action_history",
        "approvals",
        "agent_steps",
        "agent_runs",
        "tickets",
        "requests",
        "invoices",
        "customers",
        "departments",
    ):
        op.drop_table(table)
    op.execute("DROP FUNCTION reject_change_to_append_only()")
    op.execute(f"DROP ROLE IF EXISTS {APP_ROLE}")
