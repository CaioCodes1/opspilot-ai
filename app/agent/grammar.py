"""O que o modelo pode propor em cada passo. Regra determinística, a partir do que já aconteceu.

Medido no spike: livre, o modelo acertou 9 de 17 decisões; restrito assim, 15 de 17. A gramática é
só a primeira barreira, porque um modelo comprometido ou outro provedor pode ignorá-la. Por isso
o laço confere de novo cada proposta contra estas mesmas opções, e a política vem depois.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.domain.enums import StepStatus
from app.domain.knowledge import KNOWLEDGE_TOOL
from app.domain.text import normalize_text
from app.policy.engine import operations_requested
from app.tools.catalog import CATALOG, ToolClass
from app.tools.contracts import Finalizar
from app.tools.runner import ToolOutcome

FINISH = "finalizar"
_APPROVAL = "solicitar_aprovacao_humana"
_ESCALATIONS = frozenset({"criar_chamado", "encaminhar_solicitacao"})
_READS = frozenset(name for name, tool in CATALOG.items() if tool.tool_class is ToolClass.READ)
_UNRESOLVED = frozenset({"aguardando_informacao", "bloqueado"})

_CUSTOMER_SAYS_PAID = re.compile(
    r"\b(pague\w*|pagamos|quitei|quitamos|depositei|depositamos|transferi|transferimos"
    r"|fiz (o|um) (pix|ted|deposito|pagamento)|fizemos (o|um) (pix|ted|deposito|pagamento))\b"
)


@dataclass(frozen=True, slots=True)
class StepOptions:
    actions: frozenset[str]
    outcomes: frozenset[str]
    # Quais operações financeiras a mensagem do cliente pediu. Fora delas, nem a gramática oferece.
    operations: frozenset[str] = frozenset()

    @property
    def only_finish_with(self) -> str | None:
        """O desfecho, quando não há nada a escolher: só falta a mensagem."""
        if self.actions == {FINISH} and len(self.outcomes) == 1:
            return next(iter(self.outcomes))
        return None


def _succeeded(history: Sequence[ToolOutcome], tools: frozenset[str]) -> bool:
    return any(step.status is StepStatus.OK and step.tool in tools for step in history)


def _customer_paid_but_invoice_pending(message: str, history: Sequence[ToolOutcome]) -> bool:
    pending = any(
        step.tool == "consultar_pagamento"
        and step.status is StepStatus.OK
        and step.output.get("situacao") == "pendente"
        for step in history
    )
    return pending and bool(_CUSTOMER_SAYS_PAID.search(normalize_text(message)))


def _base_found_nothing(step: ToolOutcome) -> bool:
    return step.tool == KNOWLEDGE_TOOL and not step.output.get("trechos")


def options_for_step(message: str, history: Sequence[ToolOutcome]) -> StepOptions:
    requested = operations_requested(message)
    # Depois de encaminhar ou pedir aprovação, o caso saiu das mãos do agente. Isso vem antes de
    # olhar o último passo: um passo recusado depois não pode reabrir o que já foi decidido.
    if _succeeded(history, frozenset({_APPROVAL})):
        return StepOptions(frozenset({FINISH}), frozenset({"aguardando_aprovacao"}))
    if _succeeded(history, _ESCALATIONS):
        return StepOptions(frozenset({FINISH}), frozenset({"encaminhado"}))

    approval = {_APPROVAL} if requested else set()
    if not history:
        # Sem evidência, nada termina como resolvido. E "encaminhado" só vale depois de encaminhar:
        # o desfecho conta o que aconteceu no banco, não o que o modelo disse.
        return StepOptions(
            frozenset({FINISH, *_READS, *_ESCALATIONS, *approval}), _UNRESOLVED, requested
        )

    last = history[-1]
    # A recusa por falta de evidência: a base não trata do assunto, então o modelo não tem como
    # terminar como resolvido. Nem precisa acertar a recusa: a opção nem existe neste passo.
    if last.status is not StepStatus.OK or _base_found_nothing(last):
        return StepOptions(frozenset({FINISH, "encaminhar_solicitacao"}), _UNRESOLVED)

    outcomes = _UNRESOLVED
    if not _customer_paid_but_invoice_pending(message, history):
        outcomes = _UNRESOLVED | {"resolvido"}
    # `atualizar_status_chamado` não é oferecida: perguntaram só a situação de um chamado, e o
    # modelo real propôs mudá-la para `aguardando_cliente`. Nenhum cenário do plano precisa dela.
    return StepOptions(frozenset({FINISH, *_READS, *_ESCALATIONS, *approval}), outcomes, requested)


def schema_for(options: StepOptions) -> dict[str, Any]:
    """Uma união em que cada ramo é o contrato de uma ação oferecida. É o formato escolhido no
    spike: 30 de 30 respostas dentro do contrato."""
    definitions: dict[str, Any] = {}
    for action in sorted(options.actions):
        model = Finalizar if action == FINISH else CATALOG[action].input_model
        schema = model.model_json_schema()
        definitions.update(schema.pop("$defs", {}))
        if action == FINISH:
            schema["properties"]["desfecho"] = {"type": "string", "enum": sorted(options.outcomes)}
        if action == _APPROVAL:
            schema["properties"]["operacao"] = {
                "type": "string",
                "enum": sorted(options.operations),
            }
        definitions[model.__name__] = schema
    return {
        "$defs": definitions,
        "oneOf": [
            {"$ref": f"#/$defs/{Finalizar.__name__ if action == FINISH else _model_name(action)}"}
            for action in sorted(options.actions)
        ],
    }


def _model_name(action: str) -> str:
    return CATALOG[action].input_model.__name__
