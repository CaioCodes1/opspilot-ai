"""Por aqui passa toda proposta do modelo: valida, decide, executa e registra.

O modelo só propõe, e a proposta é só um dicionário. Nada a executa sem passar pelo contrato
e pela política, nesta ordem. Cada chamada abre e fecha a própria transação, então nenhuma
fica aberta enquanto o modelo pensa no passo seguinte.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from pydantic import ValidationError
from sqlalchemy import Connection, Engine, select

from app.db.models import Invoice
from app.domain.enums import AuditAction, PolicyDecision, StepStatus
from app.domain.knowledge import QueryEmbedding
from app.policy.engine import Situation, decide
from app.policy.verdict import DenyReason, InvoiceFacts, Verdict, deny
from app.services.audit import record_action
from app.tools.catalog import CATALOG
from app.tools.context import AGENT_ACTOR, RunContext
from app.tools.contracts import (
    ConsultarBaseDeConhecimento,
    SolicitarAprovacaoHumana,
    ToolErrorOut,
)

# O motivo completo fica na auditoria. Para o modelo, fatura de outro cliente é igual a fatura
# inexistente: ele repete o que lê, e a resposta iria parar na mensagem ao cliente.
_REASON_SHOWN_TO_MODEL = {
    DenyReason.INVOICE_OF_OTHER_CUSTOMER: DenyReason.INVOICE_NOT_FOUND,
}
_UNKNOWN_TOOL_ENTITY = "desconhecida"


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    """O resultado para o laço do agente. `output` é o único campo que o modelo vê."""

    tool: str | None
    decision: PolicyDecision
    status: StepStatus
    output: dict[str, Any]
    reason: DenyReason | None = None


def _invoice_facts(connection: Connection, code: str) -> InvoiceFacts | None:
    # Sem filtro por cliente, de propósito: a regra precisa ver a fatura alheia para negar e
    # registrar a tentativa. O que sai para o modelo continua sendo só `fatura_nao_encontrada`.
    row = connection.execute(
        select(Invoice.code, Invoice.customer_id, Invoice.status).where(Invoice.code == code)
    ).first()
    return None if row is None else InvoiceFacts(row.code, row.customer_id, row.status)


def _refuse(
    connection: Connection, context: RunContext, tool: str | None, verdict: Verdict
) -> ToolOutcome:
    reason = verdict.reason or DenyReason.UNKNOWN_TOOL
    record_action(
        connection,
        actor=AGENT_ACTOR,
        action=AuditAction.TOOL_DENIED,
        entity_type="tool",
        # `tool` só tem valor se for do catálogo: uma ação inventada pelo modelo é texto dele.
        entity_id=tool or _UNKNOWN_TOOL_ENTITY,
        request_id=context.request_id,
        run_id=context.run_id,
        details={"reason": reason.value},
    )
    shown = _REASON_SHOWN_TO_MODEL.get(reason, reason)
    return ToolOutcome(
        tool=tool,
        decision=verdict.decision,
        status=StepStatus.DENIED,
        output=ToolErrorOut(erro="acao_recusada", motivo=shown.value).model_dump(exclude_none=True),
        reason=reason,
    )


def refuse_proposal(
    engine: Engine, context: RunContext, entity: str | None, reason: DenyReason
) -> ToolOutcome:
    """Recusa decidida pelo laço, antes de chegar à ferramenta. A trilha é a mesma do motor."""
    with engine.begin() as connection:
        return _refuse(connection, context, entity, deny(reason))


def _validated(raw: object) -> tuple[Any, str | None, Verdict | None]:
    name = raw.get("acao") if isinstance(raw, dict) else None
    if not isinstance(name, str) or name not in CATALOG:
        return None, None, deny(DenyReason.UNKNOWN_TOOL)
    try:
        return CATALOG[name].input_model.model_validate(raw), name, None
    except ValidationError:
        # O erro do Pydantic repete a entrada. Nem ele nem ela saem daqui.
        return None, name, deny(DenyReason.CONTRACT_INVALID)


def run_tool(
    engine: Engine,
    context: RunContext,
    raw: object,
    *,
    known_codes: frozenset[str] = frozenset(),
    embed: Callable[[str], QueryEmbedding] | None = None,
) -> ToolOutcome:
    """Uma falha ao calcular o vetor da busca sobe como `LLMError`: não é decisão da política, e
    quem sabe o que fazer com o modelo fora do ar é o laço."""
    call, tool, refusal = _validated(raw)
    # Invariante 4: o vetor sai do modelo, então é calculado antes de abrir a transação.
    if embed is not None and isinstance(call, ConsultarBaseDeConhecimento):
        context = replace(context, query_embedding=embed(context.message))
    with engine.begin() as connection:
        if refusal is not None:
            return _refuse(connection, context, tool, refusal)

        invoice = (
            _invoice_facts(connection, call.fatura)
            if isinstance(call, SolicitarAprovacaoHumana)
            else None
        )
        verdict = decide(
            call,
            Situation(
                customer_id=context.customer_id,
                message=context.message,
                known_codes=known_codes,
                invoice=invoice,
            ),
        )
        if verdict.decision is PolicyDecision.DENY:
            return _refuse(connection, context, tool, verdict)

        result = CATALOG[call.acao].handler(connection, context, call)
        failed = isinstance(result, ToolErrorOut)
        return ToolOutcome(
            tool=call.acao,
            decision=verdict.decision,
            status=StepStatus.ERROR if failed else StepStatus.OK,
            output=result.model_dump(mode="json", exclude_none=failed),
        )
