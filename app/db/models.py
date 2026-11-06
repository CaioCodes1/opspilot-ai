"""Tabelas do sistema.

Toda chave estrangeira usa RESTRICT: nada aqui é apagado, e `SET NULL` seria
incompatível com o gatilho que protege a auditoria. Os códigos legíveis (CH-1042)
são a identidade que o agente e o cliente enxergam; os UUIDs não saem do backend.
"""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Computed,
    Date,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, MappedColumn, mapped_column

from app.db.base import Base, Vector, created_at, enum_type, updated_at, uuid_pk
from app.domain.access import SERVICE_SCOPES
from app.domain.enums import (
    ActorType,
    ApprovalAction,
    ApprovalStatus,
    CustomerStatus,
    DepartmentCode,
    InvoiceStatus,
    PolicyDecision,
    RequestCategory,
    RequestChannel,
    RequestStatus,
    RunOutcome,
    RunStatus,
    StepKind,
    StepStatus,
    TicketStatus,
    Urgency,
    UserRole,
)
from app.domain.knowledge import EMBEDDING_DIMENSIONS

# Os dados fictícios usam números abaixo disto, fixos para os cenários de demonstração.
FIRST_GENERATED_NUMBER = 10000


def _number() -> MappedColumn[int]:
    return mapped_column(
        BigInteger, Identity(always=False, start=FIRST_GENERATED_NUMBER), unique=True
    )


def _code(prefix: str) -> MappedColumn[str]:
    return mapped_column(
        Text, Computed(f"'{prefix}-' || number::text", persisted=True), unique=True
    )


def _fk(target: str, *, nullable: bool = False, index: bool = True) -> MappedColumn[Any]:
    return mapped_column(
        UUID(as_uuid=True),
        ForeignKey(target, ondelete="RESTRICT"),
        nullable=nullable,
        index=index,
    )


class Department(Base):
    __tablename__ = "departments"

    id: Mapped[uuid.UUID] = uuid_pk()
    code: Mapped[DepartmentCode] = mapped_column(enum_type(DepartmentCode, "code"), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    created_at: Mapped[datetime] = created_at()


class User(Base):
    """Funcionário. A API só lê esta tabela: ela não consegue criar um usuário nem
    mudar um papel, seja qual for o comando que um defeito a leve a enviar."""

    __tablename__ = "users"
    __table_args__ = (CheckConstraint("email = lower(email)", name="email_lowercase"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    number: Mapped[int] = _number()
    code: Mapped[str] = _code("USU")
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[UserRole] = mapped_column(enum_type(UserRole, "role"))
    # Usuário é desativado, nunca apagado: a auditoria continua apontando para ele.
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=text("true"))
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()


class ApiKey(Base):
    """Chave de serviço, para o n8n. A chave em si não fica guardada em lugar nenhum."""

    __tablename__ = "api_keys"
    __table_args__ = (
        CheckConstraint(
            "scopes <@ ARRAY["
            + ", ".join(f"'{scope.value}'" for scope in sorted(SERVICE_SCOPES))
            + "]::varchar[]",
            name="scopes_allowed",
        ),
        CheckConstraint("cardinality(scopes) > 0", name="scopes_not_empty"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    number: Mapped[int] = _number()
    code: Mapped[str] = _code("CHV")
    name: Mapped[str] = mapped_column(String(80))
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    # Começo da chave, para reconhecê-la numa lista. Não serve para autenticar.
    key_prefix: Mapped[str] = mapped_column(String(12))
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(32)))
    created_at: Mapped[datetime] = created_at()
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Customer(Base):
    __tablename__ = "customers"

    id: Mapped[uuid.UUID] = uuid_pk()
    number: Mapped[int] = _number()
    code: Mapped[str] = _code("CLI")
    name: Mapped[str] = mapped_column(String(160))
    contact_name: Mapped[str] = mapped_column(String(120))
    contact_email: Mapped[str] = mapped_column(String(254))
    contact_phone: Mapped[str] = mapped_column(String(32))
    status: Mapped[CustomerStatus] = mapped_column(
        enum_type(CustomerStatus, "status"), server_default=CustomerStatus.ACTIVE.value
    )
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("(status = 'paid') = (paid_at IS NOT NULL)", name="paid_has_date"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    number: Mapped[int] = _number()
    code: Mapped[str] = _code("FAT")
    customer_id: Mapped[uuid.UUID] = _fk("customers.id")
    description: Mapped[str] = mapped_column(String(200))
    # Numeric, nunca float: 0,1 + 0,2 não pode virar 0,30000000000000004 numa fatura.
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    status: Mapped[InvoiceStatus] = mapped_column(
        enum_type(InvoiceStatus, "status"), server_default=InvoiceStatus.PENDING.value
    )
    due_date: Mapped[date] = mapped_column(Date)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()


class ServiceRequest(Base):
    __tablename__ = "requests"
    __table_args__ = (
        UniqueConstraint("customer_id", "idempotency_key"),
        CheckConstraint("char_length(message) BETWEEN 1 AND 4000", name="message_length"),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    number: Mapped[int] = _number()
    code: Mapped[str] = _code("SOL")
    customer_id: Mapped[uuid.UUID] = _fk("customers.id")
    channel: Mapped[RequestChannel] = mapped_column(enum_type(RequestChannel, "channel"))
    message: Mapped[str] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    # Mesma chave com outro conteúdo é erro do cliente, não uma repetição.
    payload_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[RequestStatus] = mapped_column(
        enum_type(RequestStatus, "status"), server_default=RequestStatus.RECEIVED.value, index=True
    )
    category: Mapped[RequestCategory | None] = mapped_column(enum_type(RequestCategory, "category"))
    urgency: Mapped[Urgency | None] = mapped_column(enum_type(Urgency, "urgency"))
    department_id: Mapped[uuid.UUID | None] = _fk("departments.id", nullable=True, index=False)
    # Texto do modelo, para o funcionário ler. É dado, nunca instrução, e fora da auditoria.
    escalation_reason: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()


class Ticket(Base):
    __tablename__ = "tickets"
    __table_args__ = (
        CheckConstraint(
            "status NOT IN ('resolved', 'closed') OR resolved_at IS NOT NULL",
            name="finished_has_date",
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    number: Mapped[int] = _number()
    code: Mapped[str] = _code("CH")
    customer_id: Mapped[uuid.UUID] = _fk("customers.id")
    request_id: Mapped[uuid.UUID | None] = _fk("requests.id", nullable=True)
    department_id: Mapped[uuid.UUID] = _fk("departments.id", index=False)
    subject: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text)
    status: Mapped[TicketStatus] = mapped_column(
        enum_type(TicketStatus, "status"), server_default=TicketStatus.OPEN.value
    )
    priority: Mapped[Urgency] = mapped_column(
        enum_type(Urgency, "priority"), server_default=Urgency.MEDIUM.value
    )
    # Impede que o agente abra o mesmo chamado duas vezes ao repetir um passo.
    dedupe_key: Mapped[str | None] = mapped_column(String(128), unique=True)
    expected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at()
    updated_at: Mapped[datetime] = updated_at()


class AgentRun(Base):
    __tablename__ = "agent_runs"
    __table_args__ = (
        CheckConstraint("(status = 'completed') = (outcome IS NOT NULL)", name="outcome_matches"),
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        # Predicados literais, sem parâmetro: com parâmetro, o ON CONFLICT falha na
        # 11ª execução por conexão, quando o PostgreSQL passa ao plano genérico.
        Index(
            "uq_agent_runs_active_request",
            "request_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        Index("ix_agent_runs_queue", "available_at", postgresql_where=text("status = 'queued'")),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    request_id: Mapped[uuid.UUID] = _fk("requests.id", index=False)
    status: Mapped[RunStatus] = mapped_column(
        enum_type(RunStatus, "status"), server_default=RunStatus.QUEUED.value
    )
    outcome: Mapped[RunOutcome | None] = mapped_column(enum_type(RunOutcome, "outcome"))
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    available_at: Mapped[datetime] = created_at()
    # Se o worker morrer no meio, a execução volta à fila quando este prazo vencer.
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    model: Mapped[str | None] = mapped_column(String(80))
    prompt_version: Mapped[str | None] = mapped_column(String(32))
    input_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    output_tokens: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    error_code: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at()


class AgentStep(Base):
    """Cada passo do agente. Só cresce: um gatilho recusa alteração e remoção."""

    __tablename__ = "agent_steps"
    __table_args__ = (UniqueConstraint("run_id", "sequence"),)

    id: Mapped[uuid.UUID] = uuid_pk()
    run_id: Mapped[uuid.UUID] = _fk("agent_runs.id", index=False)
    sequence: Mapped[int] = mapped_column(Integer)
    kind: Mapped[StepKind] = mapped_column(enum_type(StepKind, "kind"))
    tool_name: Mapped[str | None] = mapped_column(String(64))
    input: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    output: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    policy_decision: Mapped[PolicyDecision | None] = mapped_column(
        enum_type(PolicyDecision, "policy_decision")
    )
    status: Mapped[StepStatus] = mapped_column(enum_type(StepStatus, "status"))
    error_code: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = created_at()


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (
        CheckConstraint("(status = 'pending') = (decided_at IS NULL)", name="decided_has_date"),
        CheckConstraint("(status = 'executed') = (executed_at IS NOT NULL)", name="executed_date"),
        # `expired` fica de fora: quem expira um pedido é o relógio, não uma pessoa.
        CheckConstraint(
            "status NOT IN ('approved', 'rejected', 'executed') OR decided_by_id IS NOT NULL",
            name="human_decision_has_author",
        ),
        Index(
            "uq_approvals_pending_action",
            "request_id",
            "payload_hash",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_pk()
    number: Mapped[int] = _number()
    code: Mapped[str] = _code("APR")
    request_id: Mapped[uuid.UUID] = _fk("requests.id", index=False)
    run_id: Mapped[uuid.UUID] = _fk("agent_runs.id", index=False)
    invoice_id: Mapped[uuid.UUID | None] = _fk("invoices.id", nullable=True)
    action: Mapped[ApprovalAction] = mapped_column(enum_type(ApprovalAction, "action"))
    # O hash amarra a aprovação a esta ação exata: qualquer mudança invalida o pedido.
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB)
    payload_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[ApprovalStatus] = mapped_column(
        enum_type(ApprovalStatus, "status"),
        server_default=ApprovalStatus.PENDING.value,
        index=True,
    )
    reason: Mapped[str] = mapped_column(Text)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by_id: Mapped[uuid.UUID | None] = _fk("users.id", nullable=True, index=False)
    decision_note: Mapped[str | None] = mapped_column(Text)
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = created_at()


class KnowledgeChunk(Base):
    """Um trecho da base de conhecimento. É a única tabela que a ingestão apaga e refaz: o original
    fica nos arquivos versionados, e o que o modelo leu em cada execução fica em `agent_steps`.

    A aplicação só lê. Um documento adulterado já fez o modelo afirmar que as faturas estavam
    quitadas (`docs/spike.md`), então quem grava aqui é a ingestão, com a credencial de migração.
    """

    __tablename__ = "knowledge_chunks"

    id: Mapped[uuid.UUID] = uuid_pk()
    # Como `cobranca#segunda-via`: estável, legível e é o que o modelo e o gabarito citam.
    source: Mapped[str] = mapped_column(Text, unique=True)
    title: Mapped[str] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text)
    embedding: Mapped[list[float]] = mapped_column(Vector(EMBEDDING_DIMENSIONS))
    embedding_model: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = created_at()


class ActionHistory(Base):
    """A trilha de auditoria. Só cresce: um gatilho recusa alteração e remoção."""

    __tablename__ = "action_history"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    occurred_at: Mapped[datetime] = created_at()
    actor_type: Mapped[ActorType] = mapped_column(enum_type(ActorType, "actor_type"))
    actor_id: Mapped[str] = mapped_column(String(128))
    action: Mapped[str] = mapped_column(String(64))
    entity_type: Mapped[str] = mapped_column(String(64))
    entity_id: Mapped[str] = mapped_column(String(64))
    request_id: Mapped[uuid.UUID | None] = _fk("requests.id", nullable=True)
    run_id: Mapped[uuid.UUID | None] = _fk("agent_runs.id", nullable=True, index=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
