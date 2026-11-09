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


class UserRole(StrEnum):
    OPERATOR = "operator"
    FINANCIAL_APPROVER = "financial_approver"
    VIEWER = "viewer"
    ADMIN = "admin"


class Permission(StrEnum):
    """O que uma rota exige. A rota pede a permissão, nunca o nome de um papel: assim,
    mudar o que um papel pode fazer é mudar uma tabela, não procurar `if` pelo código."""

    REQUESTS_CREATE = "requests:create"
    REQUESTS_READ = "requests:read"
    DASHBOARD_READ = "dashboard:read"
    APPROVALS_READ = "approvals:read"
    APPROVALS_DECIDE = "approvals:decide"
    API_KEYS_MANAGE = "api_keys:manage"
    AUDIT_READ = "audit:read"


class AuditAction(StrEnum):
    LOGIN_SUCCEEDED = "auth.login_succeeded"
    LOGIN_FAILED = "auth.login_failed"
    ACCESS_DENIED = "auth.access_denied"
    API_KEY_CREATED = "api_key.created"
    API_KEY_REVOKED = "api_key.revoked"
    USER_CREATED = "user.created"
    USER_PASSWORD_RESET = "user.password_reset"  # noqa: S105 - nome de ação, não uma senha
    TICKET_CREATED = "ticket.created"
    TICKET_STATUS_CHANGED = "ticket.status_changed"
    REQUEST_CREATED = "request.created"
    REQUEST_ESCALATED = "request.escalated"
    DECISION_RECORDED = "agent.decision_recorded"
    APPROVAL_REQUESTED = "approval.requested"
    APPROVAL_APPROVED = "approval.approved"
    APPROVAL_REJECTED = "approval.rejected"
    APPROVAL_EXPIRED = "approval.expired"
    INVOICE_SETTLED = "invoice.settled"
    TOOL_DENIED = "agent.tool_denied"
