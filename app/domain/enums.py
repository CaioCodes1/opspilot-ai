from enum import StrEnum


class DepartmentCode(StrEnum):
    FINANCIAL = "financial"
    TECHNICAL = "technical"
    REGISTRATION = "registration"
    ADMINISTRATIVE = "administrative"


class CustomerStatus(StrEnum):
    ACTIVE = "active"
    INACTIVE = "inactive"


class InvoiceStatus(StrEnum):
    """Fatura vencida não é um estado guardado: é pendente com vencimento no passado.
    Assim, nenhum job precisa atualizar a coluna para ela continuar verdadeira."""

    PENDING = "pending"
    PAID = "paid"
    CANCELLED = "cancelled"


class RequestChannel(StrEnum):
    API = "api"
    N8N = "n8n"
    DASHBOARD = "dashboard"


class RequestCategory(StrEnum):
    FINANCIAL = "financial"
    BILLING = "billing"
    REGISTRATION = "registration"
    TECHNICAL_SUPPORT = "technical_support"
    ADMINISTRATIVE = "administrative"
    OTHER = "other"


class Urgency(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class RequestStatus(StrEnum):
    RECEIVED = "received"
    PROCESSING = "processing"
    RESOLVED = "resolved"
    AWAITING_INFO = "awaiting_info"
    ESCALATED = "escalated"
    AWAITING_APPROVAL = "awaiting_approval"
    BLOCKED = "blocked"
    FAILED = "failed"


class TicketStatus(StrEnum):
    OPEN = "open"
    IN_PROGRESS = "in_progress"
    WAITING_CUSTOMER = "waiting_customer"
    RESOLVED = "resolved"
    CLOSED = "closed"


class RunStatus(StrEnum):
    """A mecânica da execução. O que o agente decidiu fica em RunOutcome."""

    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class RunOutcome(StrEnum):
    RESOLVED = "resolved"
    AWAITING_INFO = "awaiting_info"
    ESCALATED = "escalated"
    AWAITING_APPROVAL = "awaiting_approval"
    BLOCKED = "blocked"


class StepKind(StrEnum):
    CLASSIFICATION = "classification"
    TOOL_CALL = "tool_call"
    DECISION = "decision"


class StepStatus(StrEnum):
    OK = "ok"
    DENIED = "denied"
    ERROR = "error"


class PolicyDecision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    REQUIRE_APPROVAL = "require_approval"


class ApprovalAction(StrEnum):
    MANUAL_SETTLEMENT = "manual_settlement"
    REFUND = "refund"
    AMOUNT_ADJUSTMENT = "amount_adjustment"


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    EXECUTED = "executed"


class ActorType(StrEnum):
    AGENT = "agent"
    USER = "user"
    SERVICE = "service"
    SYSTEM = "system"
