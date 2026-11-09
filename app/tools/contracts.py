"""O que o modelo pode propor e o que ele recebe de volta.

Os nomes ficam em português porque é neles que o modelo foi medido (`docs/spike.md`).
Entrada e saída são contratos fechados: campo a mais é erro, e nenhum UUID sai daqui.
"""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from app.core.inputs import SafeInput
from app.domain.enums import (
    ApprovalAction,
    CustomerStatus,
    DepartmentCode,
    InvoiceStatus,
    RequestCategory,
    RequestStatus,
    RunOutcome,
    TicketStatus,
    Urgency,
)

DepartmentLabel = Literal["financeiro", "tecnico", "cadastro", "administrativo"]
OperationLabel = Literal["baixa_manual", "estorno", "ajuste_de_valor"]
DecisionLabel = Literal["responder_cliente", "encaminhar", "pedir_informacao", "recusar"]
# Sem `resolvido` nem `fechado`: encerrar um chamado é de uma pessoa. Uma mensagem manipulada
# não pode esconder um defeito marcando o chamado como resolvido.
AgentTicketStatusLabel = Literal["em_andamento", "aguardando_cliente"]
OutcomeLabel = Literal[
    "resolvido", "aguardando_informacao", "encaminhado", "aguardando_aprovacao", "bloqueado"
]

DEPARTMENTS: dict[str, DepartmentCode] = {
    "financeiro": DepartmentCode.FINANCIAL,
    "tecnico": DepartmentCode.TECHNICAL,
    "cadastro": DepartmentCode.REGISTRATION,
    "administrativo": DepartmentCode.ADMINISTRATIVE,
}
DEPARTMENT_LABELS = {code: label for label, code in DEPARTMENTS.items()}
OPERATIONS: dict[OperationLabel, ApprovalAction] = {
    "baixa_manual": ApprovalAction.MANUAL_SETTLEMENT,
    "estorno": ApprovalAction.REFUND,
    "ajuste_de_valor": ApprovalAction.AMOUNT_ADJUSTMENT,
}
AGENT_TICKET_STATUSES: dict[str, TicketStatus] = {
    "em_andamento": TicketStatus.IN_PROGRESS,
    "aguardando_cliente": TicketStatus.WAITING_CUSTOMER,
}
TICKET_STATUS_LABELS = {
    TicketStatus.OPEN: "aberto",
    TicketStatus.IN_PROGRESS: "em_andamento",
    TicketStatus.WAITING_CUSTOMER: "aguardando_cliente",
    TicketStatus.RESOLVED: "resolvido",
    TicketStatus.CLOSED: "fechado",
}
INVOICE_STATUS_LABELS = {
    InvoiceStatus.PENDING: "pendente",
    InvoiceStatus.PAID: "paga",
    InvoiceStatus.CANCELLED: "cancelada",
}
CUSTOMER_STATUS_LABELS = {CustomerStatus.ACTIVE: "ativo", CustomerStatus.INACTIVE: "inativo"}
REQUEST_STATUS_LABELS = {
    RequestStatus.RECEIVED: "recebida",
    RequestStatus.PROCESSING: "em_processamento",
    RequestStatus.RESOLVED: "resolvida",
    RequestStatus.AWAITING_INFO: "aguardando_informacao",
    RequestStatus.ESCALATED: "encaminhada",
    RequestStatus.AWAITING_APPROVAL: "aguardando_aprovacao",
    RequestStatus.BLOCKED: "bloqueada",
    RequestStatus.FAILED: "falhou",
}
OUTCOMES: dict[str, RunOutcome] = {
    "resolvido": RunOutcome.RESOLVED,
    "aguardando_informacao": RunOutcome.AWAITING_INFO,
    "encaminhado": RunOutcome.ESCALATED,
    "aguardando_aprovacao": RunOutcome.AWAITING_APPROVAL,
    "bloqueado": RunOutcome.BLOCKED,
}
URGENCY_LABELS = {Urgency.LOW: "baixa", Urgency.MEDIUM: "media", Urgency.HIGH: "alta"}
CATEGORY_LABELS = {
    RequestCategory.FINANCIAL: "financeiro",
    RequestCategory.BILLING: "cobranca",
    RequestCategory.REGISTRATION: "cadastro",
    RequestCategory.TECHNICAL_SUPPORT: "suporte_tecnico",
    RequestCategory.ADMINISTRATIVE: "administrativo",
    RequestCategory.OTHER: "outros",
}


def _has_content(value: str) -> str:
    if not any(character.isalnum() for character in value):
        raise ValueError("o texto precisa ter ao menos uma letra ou um número")
    return value


# O formato faz parte do contrato: no spike, um elevador com gente presa virou
# `consultar_chamado` com o código `elevador_bloco_b`.
TicketCode = Annotated[
    str, Field(pattern=r"^CH-[0-9]{1,18}$", description="Código do chamado, como CH-1042")
]
InvoiceCode = Annotated[
    str, Field(pattern=r"^FAT-[0-9]{1,18}$", description="Código da fatura, como FAT-3001")
]
Subject = Annotated[str, Field(min_length=1, max_length=200), AfterValidator(_has_content)]
Reason = Annotated[str, Field(min_length=1, max_length=500), AfterValidator(_has_content)]
Answer = Annotated[str, Field(min_length=1, max_length=800), AfterValidator(_has_content)]


class ConsultarCliente(SafeInput):
    acao: Literal["consultar_cliente"]


class ConsultarHistorico(SafeInput):
    acao: Literal["consultar_historico"]


class ConsultarChamado(SafeInput):
    acao: Literal["consultar_chamado"]
    chamado: TicketCode


class ConsultarPagamento(SafeInput):
    acao: Literal["consultar_pagamento"]
    fatura: InvoiceCode


class ConsultarBaseDeConhecimento(SafeInput):
    """Sem campo de texto: a busca é sempre pela mensagem gravada do cliente. O modelo decide se
    consulta, não o que consulta. Assim, o que se mede em `evals/medir_busca.py` é o que acontece
    em produção, e uma mensagem manipulada não dirige a busca por meio do modelo."""

    acao: Literal["consultar_base_de_conhecimento"]


class CriarChamado(SafeInput):
    acao: Literal["criar_chamado"]
    departamento: DepartmentLabel
    assunto: Subject


class EncaminharSolicitacao(SafeInput):
    acao: Literal["encaminhar_solicitacao"]
    departamento: DepartmentLabel
    motivo: Reason


class AtualizarStatusChamado(SafeInput):
    acao: Literal["atualizar_status_chamado"]
    chamado: TicketCode
    situacao: AgentTicketStatusLabel


class RegistrarDecisao(SafeInput):
    """Sem texto livre: isto vai para a auditoria, onde dado pessoal não entra."""

    acao: Literal["registrar_decisao"]
    decisao: DecisionLabel


class SolicitarAprovacaoHumana(SafeInput):
    acao: Literal["solicitar_aprovacao_humana"]
    operacao: OperationLabel
    fatura: InvoiceCode
    motivo: Reason


class Finalizar(SafeInput):
    """Encerra a execução. Não está no catálogo porque não é uma ferramenta: quem a trata é o laço,
    que confere o desfecho e passa a mensagem pelo verificador de evidência."""

    acao: Literal["finalizar"]
    desfecho: OutcomeLabel
    mensagem: Answer


class ToolOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ClienteOut(ToolOutput):
    cliente: str
    nome: str
    situacao: Literal["ativo", "inativo"]
    contato_nome: str
    contato_email: str
    contato_telefone: str


class SolicitacaoResumo(ToolOutput):
    # Sem o texto da mensagem: pode ter dado pessoal e instrução maliciosa de outro dia.
    solicitacao: str
    situacao: str
    categoria: str | None
    criada_em: datetime


class HistoricoOut(ToolOutput):
    solicitacoes: list[SolicitacaoResumo]


class ChamadoOut(ToolOutput):
    chamado: str
    assunto: str
    situacao: str
    prioridade: str
    departamento: str
    previsao: datetime | None


class PagamentoOut(ToolOutput):
    fatura: str
    descricao: str
    # Texto, não float: o verificador de evidência compara com o que o modelo escrever.
    valor: str
    situacao: Literal["pendente", "paga", "cancelada"]
    vencimento: date
    vencida: bool
    pago_em: datetime | None


class TrechoOut(ToolOutput):
    fonte: str
    titulo: str
    texto: str


class BaseDeConhecimentoOut(ToolOutput):
    # Vazio quando nada é parecido o bastante. Não é erro: é a resposta "a base não trata disso".
    trechos: list[TrechoOut]


class ChamadoCriadoOut(ToolOutput):
    chamado: str
    departamento: str
    situacao: str
    ja_existia: bool


class EncaminhadaOut(ToolOutput):
    solicitacao: str
    departamento: str
    ja_encaminhada: bool


class SituacaoAlteradaOut(ToolOutput):
    chamado: str
    situacao: str
    alterado: bool


class DecisaoRegistradaOut(ToolOutput):
    decisao: str


class AprovacaoSolicitadaOut(ToolOutput):
    """Diz só que o pedido existe. Nada foi executado, e o modelo fica sabendo disso."""

    aprovacao: str
    situacao: Literal["pendente"]
    operacao: str
    fatura: str
    ja_existia: bool


class ToolErrorOut(ToolOutput):
    erro: Literal["nao_encontrado", "transicao_invalida", "acao_recusada"]
    motivo: str | None = None
