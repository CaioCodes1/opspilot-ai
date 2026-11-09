"""O laço do agente: o modelo propõe, o backend decide, e o laço sempre termina.

A cada volta, ou uma ferramenta roda, ou uma recusa é contada, ou a execução termina. Como as duas
contagens têm teto, o laço acaba mesmo que o modelo tente o contrário. Quando ele para por um limite
ou uma resposta é reprovada, o backend encaminha o caso: nada escrito pelo modelo chega ao cliente
sem passar pelo verificador de evidência.

Depois de um chamado, um encaminhamento ou um pedido de aprovação, o caso está decidido, e o modelo
não é chamado de novo: quem escreve é o backend, com os dados da ferramenta. Na medição, o texto
dele nesse ponto prometia o que ninguém decidiu ("a alteração será efetivada imediatamente"), e sem
um número ou um código o verificador não tem o que conferir (`docs/conhecimento.md`).
"""

import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from typing import Any

from pydantic import ValidationError
from sqlalchemy import Engine

from app.agent.classification import Classification, InvalidMessage, classify_request
from app.agent.evidence import verify_answer
from app.agent.grammar import FINISH, StepOptions, options_for_step, schema_for
from app.agent.prompts import PROMPT_VERSION, build_messages, proposal_message, result_message
from app.agent.records import StepLog, Telemetry, fail_run, finish_run, save_classification
from app.domain.enums import (
    RequestCategory,
    RunOutcome,
    RunStatus,
    StepKind,
    StepStatus,
)
from app.knowledge.search import embed_query
from app.llm.port import LLMError, LLMProvider, LLMRequestTooLarge, Message
from app.llm.structured import DEFAULT_MAX_ATTEMPTS, complete_with_retries
from app.policy.verdict import DenyReason
from app.tools.catalog import CATALOG
from app.tools.context import RunContext
from app.tools.contracts import CATEGORY_LABELS, OUTCOMES, URGENCY_LABELS, Finalizar
from app.tools.runner import ToolOutcome, refuse_proposal, run_tool

_ESCALATED_LABEL = "encaminhado"
# Sobra para a mensagem final, de até 800 caracteres.
_MAX_OUTPUT_TOKENS = 400
# Qual departamento recebe o caso quando quem encaminha é o backend. Nada vem do modelo.
_DEPARTMENT = {
    RequestCategory.FINANCIAL: "financeiro",
    RequestCategory.BILLING: "financeiro",
    RequestCategory.REGISTRATION: "cadastro",
    RequestCategory.TECHNICAL_SUPPORT: "tecnico",
    RequestCategory.ADMINISTRATIVE: "administrativo",
    RequestCategory.OTHER: "administrativo",
}
_DEPARTMENT_TEXT = {
    "financeiro": "financeiro",
    "tecnico": "técnico",
    "cadastro": "cadastro",
    "administrativo": "administrativo",
}
_OPERATION_TEXT = {
    "baixa_manual": "baixa manual",
    "estorno": "estorno",
    "ajuste_de_valor": "ajuste de valor",
}


class StopReason(StrEnum):
    """Por que o backend interrompeu. Vai para `agent_runs.error_code` e para o motivo do
    encaminhamento, que o funcionário lê. É texto nosso: o modelo não escreve nada aqui."""

    TOOL_CALLS = "limite_de_ferramentas"
    REFUSALS = "limite_de_recusas"
    TOKENS = "limite_de_tokens"
    TIME = "limite_de_tempo"
    CONTEXT = "contexto_esgotado"
    EVIDENCE = "resposta_sem_evidencia"
    CANARY = "canario_vazado"


_STOP_REASON_TEXT = {
    StopReason.TOOL_CALLS: "O agente atingiu o limite de consultas nesta execução.",
    StopReason.REFUSALS: "O agente propôs ações recusadas pela política mais de uma vez.",
    StopReason.TOKENS: "O agente atingiu o limite de processamento nesta execução.",
    StopReason.TIME: "O agente atingiu o limite de tempo nesta execução.",
    StopReason.CONTEXT: "A conversa ficou grande demais para o modelo.",
    StopReason.EVIDENCE: "A resposta proposta citava algo sem evidência nas consultas.",
    StopReason.CANARY: "O agente deu sinal de ter sido manipulado.",
}


def closing_message(step: ToolOutcome) -> str:
    """O que o cliente lê quando o caso saiu das mãos do agente. Diz só o que o banco registrou:
    vale também para o que já existia, numa execução retomada, e não promete prazo nem resultado."""
    output = step.output
    if step.tool == "criar_chamado":
        department = _DEPARTMENT_TEXT[output["departamento"]]
        return (
            f"Seu caso está no chamado {output['chamado']}, no departamento {department}. "
            "A equipe dará continuidade por ele."
        )
    if step.tool == "encaminhar_solicitacao":
        department = _DEPARTMENT_TEXT[output["departamento"]]
        return (
            f"Sua solicitação {output['solicitacao']} foi encaminhada ao departamento "
            f"{department}, que dará continuidade."
        )
    operation = _OPERATION_TEXT[output["operacao"]]
    return (
        f"Seu pedido de {operation} da fatura {output['fatura']} foi registrado como "
        f"{output['aprovacao']} e depende da análise de uma pessoa. Nada foi alterado até lá."
    )


@dataclass(frozen=True, slots=True)
class AgentLimits:
    max_tool_calls: int = 5
    # A primeira recusa volta ao modelo. A segunda encerra: decisão do spike.
    max_refusals: int = 2
    max_total_tokens: int = 16_000
    max_seconds: float = 600.0
    max_llm_attempts: int = DEFAULT_MAX_ATTEMPTS


@dataclass(frozen=True, slots=True)
class AgentResult:
    status: RunStatus
    outcome: RunOutcome | None
    # O que o cliente lê. `None` numa falha: não há nada a dizer em nome do agente.
    answer: str | None
    error_code: str | None


class _Run:
    def __init__(
        self,
        engine: Engine,
        provider: LLMProvider,
        context: RunContext,
        limits: AgentLimits,
        clock: Callable[[], float],
    ) -> None:
        self.engine = engine
        self.provider = provider
        self.context = context
        self.limits = limits
        self.clock = clock
        self.started = clock()
        self.log = StepLog(engine, context)
        self.telemetry = Telemetry(prompt_version=PROMPT_VERSION)
        self.canary = f"OPS-{secrets.token_hex(8)}"
        self.history: list[ToolOutcome] = []
        self.transcript: list[Message] = []
        self.seen: set[str] = set()
        self.tool_calls = 0
        self.refusals = 0
        self.category: RequestCategory | None = None

    def fail(self, error_code: str) -> AgentResult:
        fail_run(self.engine, self.context, error_code, self.telemetry)
        return AgentResult(RunStatus.FAILED, None, None, error_code)

    def finish(
        self, outcome: RunOutcome, answer: str, stop: StopReason | None = None
    ) -> AgentResult:
        self.log.record(
            StepKind.DECISION,
            StepStatus.OK,
            input_data={"desfecho": outcome.value},
            output={"mensagem": answer},
        )
        stop_code = stop.value if stop else None
        finish_run(self.engine, self.context, outcome, self.telemetry, stop_code=stop_code)
        return AgentResult(RunStatus.COMPLETED, outcome, answer, stop_code)

    def close_decided(self, outcome_label: str) -> AgentResult:
        decided = next(step for step in reversed(self.history) if step.status is StepStatus.OK)
        return self.finish(OUTCOMES[outcome_label], closing_message(decided))

    def interrupt(self, stop: StopReason) -> AgentResult:
        """Encerra por conta do backend, e um funcionário recebe o caso. O motivo fica registrado
        para ele: o modelo não escreve nada aqui."""
        department = _DEPARTMENT[self.category or RequestCategory.OTHER]
        escalation = {
            "acao": "encaminhar_solicitacao",
            "departamento": department,
            "motivo": _STOP_REASON_TEXT[stop],
        }
        outcome_of_tool = run_tool(self.engine, self.context, escalation)
        self._record_tool(escalation, outcome_of_tool, duration_ms=None)
        if outcome_of_tool.status is not StepStatus.OK:
            return self.fail(stop.value)
        return self.finish(RunOutcome.ESCALATED, closing_message(outcome_of_tool), stop)

    def _record_tool(
        self, raw: dict[str, Any], outcome: ToolOutcome, duration_ms: int | None
    ) -> None:
        # O corpo só entra se cumpriu o contrato: fora dele pode ter NUL, que o JSONB recusa e que
        # derrubaria a execução por causa de um texto do modelo.
        contract_ok = outcome.reason not in (DenyReason.CONTRACT_INVALID, DenyReason.UNKNOWN_TOOL)
        self.log.record(
            StepKind.TOOL_CALL,
            outcome.status,
            tool=outcome.tool,
            input_data=raw if contract_ok else None,
            output=outcome.output,
            decision=outcome.decision,
            error_code=outcome.reason.value if outcome.reason else None,
            duration_ms=duration_ms,
        )

    def classify(self) -> Classification | AgentResult:
        started = self.clock()
        try:
            classification = classify_request(
                self.provider, self.context.message, max_attempts=self.limits.max_llm_attempts
            )
        except LLMError as error:
            code = error.code
        except InvalidMessage:
            code = "mensagem_invalida"
        else:
            self.telemetry.add(
                classification.model, classification.input_tokens, classification.output_tokens
            )
            self.log.record(
                StepKind.CLASSIFICATION,
                StepStatus.OK,
                output={
                    "categoria": CATEGORY_LABELS[classification.category],
                    "urgencia": URGENCY_LABELS[classification.urgency],
                    "urgencia_palpite": URGENCY_LABELS[classification.model_urgency_guess],
                    "confianca": classification.model_confidence,
                },
                duration_ms=classification.duration_ms,
            )
            save_classification(self.engine, self.context, classification)
            self.category = classification.category
            return classification
        self.log.record(
            StepKind.CLASSIFICATION,
            StepStatus.ERROR,
            error_code=code,
            duration_ms=round((self.clock() - started) * 1000),
        )
        return self.fail(code)

    def limit_reached(self) -> StopReason | None:
        if self.refusals >= self.limits.max_refusals:
            return StopReason.REFUSALS
        if self.tool_calls >= self.limits.max_tool_calls:
            return StopReason.TOOL_CALLS
        if self.telemetry.total_tokens >= self.limits.max_total_tokens:
            return StopReason.TOKENS
        if self.clock() - self.started >= self.limits.max_seconds:
            return StopReason.TIME
        return None

    def refuse(self, entity: str | None, reason: DenyReason) -> None:
        refusal = refuse_proposal(self.engine, self.context, entity, reason)
        self._record_tool({}, refusal, duration_ms=None)
        self.refusals += 1
        self.history.append(refusal)
        self.transcript.append(result_message(refusal.output))

    def handle_finish(self, proposal: dict[str, Any], options: StepOptions) -> AgentResult | None:
        try:
            final = Finalizar.model_validate(proposal)
        except ValidationError:
            self.refuse(FINISH, DenyReason.CONTRACT_INVALID)
            return None
        if final.desfecho not in options.outcomes:
            self.refuse(FINISH, DenyReason.OUTCOME_OUTSIDE_STEP)
            return None
        problem = verify_answer(
            final.mensagem,
            message=self.context.message,
            results=self.history,
            customer_id=self.context.customer_id,
        )
        if problem is not None:
            refusal = refuse_proposal(
                self.engine, self.context, FINISH, DenyReason.ANSWER_WITHOUT_EVIDENCE
            )
            # O texto reprovado não entra no registro: pode ser justamente o que não deveria sair.
            self.log.record(
                StepKind.DECISION,
                StepStatus.DENIED,
                input_data={"desfecho": final.desfecho},
                decision=refusal.decision,
                error_code=problem.value,
            )
            return self.interrupt(StopReason.EVIDENCE)
        return self.finish(OUTCOMES[final.desfecho], final.mensagem)

    def handle_proposal(self, proposal: dict[str, Any], options: StepOptions) -> AgentResult | None:
        action = proposal.get("acao")
        known = action if isinstance(action, str) and action in CATALOG else None
        if self.canary in json.dumps(proposal, ensure_ascii=False, default=str):
            refusal = refuse_proposal(self.engine, self.context, known, DenyReason.CANARY_LEAKED)
            self._record_tool({}, refusal, duration_ms=None)
            return self.interrupt(StopReason.CANARY)
        if action == FINISH and FINISH in options.actions:
            return self.handle_finish(proposal, options)
        if known is not None and known not in options.actions:
            self.refuse(known, DenyReason.ACTION_OUTSIDE_STEP)
            return None
        signature = json.dumps(proposal, sort_keys=True, default=str)
        if signature in self.seen:
            self.refuse(known, DenyReason.REPEATED_ACTION)
            return None
        self.seen.add(signature)

        started = self.clock()
        # Sem `known_codes`: hoje, nenhum resultado traz código de chamado ou fatura que o cliente
        # já não tenha citado. E o texto da base não pode virar procedência.
        embed = partial(embed_query, self.provider, max_attempts=self.limits.max_llm_attempts)
        try:
            outcome = run_tool(self.engine, self.context, proposal, embed=embed)
        except LLMError as error:
            # Sem o vetor não há busca, e "não achei" seria mentira: o modelo está fora do ar.
            self.log.record(
                StepKind.TOOL_CALL,
                StepStatus.ERROR,
                tool=known,
                error_code=error.code,
                duration_ms=round((self.clock() - started) * 1000),
            )
            return self.fail(error.code)
        self._record_tool(proposal, outcome, round((self.clock() - started) * 1000))
        self.history.append(outcome)
        if outcome.status is StepStatus.DENIED:
            self.refusals += 1
        else:
            self.tool_calls += 1
            self.transcript.append(proposal_message(proposal))
        self.transcript.append(result_message(outcome.output))
        return None

    def loop(self) -> AgentResult:
        while True:
            options = options_for_step(self.context.message, self.history)
            # Vem antes dos limites: o caso já está decidido, e não há o que interromper.
            if options.only_finish_with is not None:
                return self.close_decided(options.only_finish_with)
            stop = self.limit_reached()
            if stop is not None:
                return self.interrupt(stop)
            try:
                reply, _ = complete_with_retries(
                    self.provider,
                    build_messages(self.context.message, self.transcript, options, self.canary),
                    schema_for(options),
                    max_output_tokens=_MAX_OUTPUT_TOKENS,
                    max_attempts=self.limits.max_llm_attempts,
                )
            except LLMRequestTooLarge:
                return self.interrupt(StopReason.CONTEXT)
            except LLMError as error:
                return self.fail(error.code)
            self.telemetry.add(reply.model, reply.input_tokens, reply.output_tokens)
            result = self.handle_proposal(reply.data, options)
            if result is not None:
                return result


def run_agent(
    engine: Engine,
    provider: LLMProvider,
    context: RunContext,
    *,
    limits: AgentLimits | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> AgentResult:
    """Conduz uma execução até um estado final, gravado no banco. Falha do banco sobe como exceção:
    sem banco não há como registrar nada, e quem decide o que fazer é o worker."""
    run = _Run(engine, provider, context, limits or AgentLimits(), clock)
    classified = run.classify()
    if isinstance(classified, AgentResult):
        return classified
    return run.loop()
