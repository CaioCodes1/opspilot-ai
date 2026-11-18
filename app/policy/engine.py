"""O motor de política: decide sem banco, sem rede e sem modelo.

É uma função pura. Recebe a proposta e os fatos que o backend já levantou e devolve um
veredito. A confiança declarada pelo modelo não entra aqui: nem é um parâmetro.
"""

import re
import uuid
from dataclasses import dataclass, field

from app.domain.enums import InvoiceStatus
from app.policy.settlement import decide_settlement
from app.policy.verdict import ALLOW, REQUIRE_APPROVAL, DenyReason, InvoiceFacts, Verdict, deny
from app.tools.catalog import CATALOG, ToolClass
from app.tools.contracts import OperationLabel, SolicitarAprovacaoHumana

_CODE = re.compile(r"\b(?:CH|FAT|CLI|SOL|APR)-[0-9]{1,18}\b", re.IGNORECASE)

# O que na mensagem do cliente conta como pedir cada operação. O modelo não escolhe sozinho
# pedir um estorno, nem transforma um pedido de ajuste em estorno.
_REQUESTED_BY_CUSTOMER = {
    # Só o substantivo ("quero a baixa", "deem baixa"). O verbo enganava: "não baixou no sistema"
    # é reclamação de pagamento, e "baixar o boleto" é fazer o download. Quem escrever
    # "baixem a fatura" não consegue pedir aprovação e vai para o financeiro: erra para o lado
    # de pôr uma pessoa, não de criar pedido falso na fila.
    "baixa_manual": re.compile(r"\bbaixa\b", re.IGNORECASE),
    "estorno": re.compile(r"\b(?:estorn|reembols|devol)\w*", re.IGNORECASE),
    "ajuste_de_valor": re.compile(r"\bajust\w*", re.IGNORECASE),
}
_AUTOMATIC = frozenset({ToolClass.READ, ToolClass.LOW_RISK_WRITE, ToolClass.INTERNAL})
_REQUIRED_STATUS = {
    "estorno": (InvoiceStatus.PAID, DenyReason.INVOICE_NOT_PAID),
    "ajuste_de_valor": (InvoiceStatus.PENDING, DenyReason.INVOICE_NOT_PENDING),
}


def codes_in(text: str) -> frozenset[str]:
    return frozenset(code.upper() for code in _CODE.findall(text))


def operations_requested(message: str) -> frozenset[str]:
    return frozenset(
        operation
        for operation, pattern in _REQUESTED_BY_CUSTOMER.items()
        if pattern.search(message)
    )


@dataclass(frozen=True, slots=True)
class Situation:
    """Os fatos da decisão. Quem preenche é o backend, a cada passo."""

    customer_id: uuid.UUID
    message: str
    # Códigos que apareceram nos resultados das ferramentas até aqui.
    known_codes: frozenset[str] = field(default_factory=frozenset)
    invoice: InvoiceFacts | None = None


def invoice_allows(
    operation: OperationLabel, invoice: InvoiceFacts | None, customer_id: uuid.UUID
) -> Verdict:
    """A parte da regra que depende da fatura. Roda quando o agente pede e de novo quando um
    humano aprova: entre um momento e outro, a fatura pode ter sido paga por outro caminho."""
    if operation == "baixa_manual":
        return decide_settlement(invoice, customer_id)
    if invoice is None:
        return deny(DenyReason.INVOICE_NOT_FOUND)
    if invoice.customer_id != customer_id:
        return deny(DenyReason.INVOICE_OF_OTHER_CUSTOMER)
    required, reason = _REQUIRED_STATUS[operation]
    return REQUIRE_APPROVAL if invoice.status == required else deny(reason)


def _decide_approval(call: SolicitarAprovacaoHumana, situation: Situation) -> Verdict:
    if not _REQUESTED_BY_CUSTOMER[call.operacao].search(situation.message):
        return deny(DenyReason.OPERATION_NOT_REQUESTED)
    return invoice_allows(call.operacao, situation.invoice, situation.customer_id)


def decide(call: object, situation: Situation) -> Verdict:
    """`call` é um contrato já validado. Nega o que não reconhecer, em vez de liberar."""
    name = getattr(call, "acao", None)
    tool = CATALOG.get(name) if isinstance(name, str) else None
    if tool is None or not isinstance(call, tool.input_model):
        return deny(DenyReason.UNKNOWN_TOOL)

    # Formato o contrato já garantiu. Aqui é a procedência: o código precisa ter vindo do
    # cliente ou de um resultado. O modelo não pode testar códigos até acertar um.
    sources = codes_in(situation.message) | situation.known_codes
    for field_name in ("chamado", "fatura"):
        code = getattr(call, field_name, None)
        if code is not None and code not in sources:
            return deny(DenyReason.CODE_WITHOUT_SOURCE)

    if isinstance(call, SolicitarAprovacaoHumana):
        return _decide_approval(call, situation)
    # Lista do que libera, não do que barra: uma classe nova, sem regra escrita, é negada.
    return ALLOW if tool.tool_class in _AUTOMATIC else deny(DenyReason.UNKNOWN_TOOL)
