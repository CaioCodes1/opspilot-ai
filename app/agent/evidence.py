"""O verificador de evidência: o que a resposta afirma precisa constar nas ferramentas da execução.

Códigos, números, datas e situações são conferidos com os resultados das ferramentas. A única fonte
fora deles é a mensagem do cliente, e só para códigos: ele pode citar o chamado de que está falando,
mas não pode ditar o valor que o agente vai confirmar.

Pega valor inventado, não erro de sentido. E a afirmação de pagamento tem regra própria
(`app/policy/paid_claim.py`), porque "todas as faturas foram quitadas" não tem nada para conferir.

A base de conhecimento prova regras, não fatos de um caso. Um número da base pode ser citado ("multa
de 2%"), mas um código nela não vale como evidência, e o texto dela nunca prova que uma fatura foi
paga, nem a situação de uma fatura ou de um chamado específico.

**Limitações:** número por extenso e paráfrase passam. O erro favorecido é o contrário: uma resposta
correta que cite algo fora dos resultados é reprovada e o caso vai para um humano. A etapa 12 mede
quanto isso custa.
"""

import re
import uuid
from collections.abc import Iterator, Sequence
from decimal import Decimal
from enum import StrEnum
from typing import Any

from app.domain.enums import PolicyDecision, StepStatus
from app.domain.knowledge import KNOWLEDGE_TOOL
from app.domain.text import normalize_text
from app.policy.engine import codes_in
from app.policy.paid_claim import decide_paid_claim
from app.policy.verdict import InvoiceFacts
from app.tools.contracts import INVOICE_STATUS_LABELS
from app.tools.runner import ToolOutcome


class EvidenceProblem(StrEnum):
    CODE = "codigo_sem_evidencia"
    DATE = "data_sem_evidencia"
    NUMBER = "numero_sem_evidencia"
    STATUS = "situacao_sem_evidencia"
    PAID_CLAIM = "pagamento_sem_evidencia"


_CODE_TEXT = re.compile(r"\b(?:CH|FAT|CLI|SOL|APR)-[0-9]{1,18}\b", re.IGNORECASE)
_ISO_DATE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})(?:T[0-9:.+-]+Z?)?")
_LOCAL_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b")
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_MONTHS = (
    "janeiro",
    "fevereiro",
    "marco",
    "abril",
    "maio",
    "junho",
    "julho",
    "agosto",
    "setembro",
    "outubro",
    "novembro",
    "dezembro",
)
# Medido com o modelo real: é assim que ele escreve datas. Compara no texto normalizado.
_WRITTEN_DATE = re.compile(rf"\b(\d{{1,2}}) de ({'|'.join(_MONTHS)})(?: de (\d{{4}}))?\b")

# Cada termo só pode aparecer se uma das situações à direita constar em algum resultado.
_STATUS_TERMS = (
    (re.compile(r"\bem aberto\b"), frozenset({"pendente", "aberto"})),
    (re.compile(r"\bem andamento\b"), frozenset({"em andamento"})),
    (re.compile(r"\baguardando (o )?cliente\b"), frozenset({"aguardando cliente"})),
    (
        # "Previsto para ser resolvido" fala do futuro: não afirma a situação de agora.
        re.compile(r"(?<!\bser )(?<!\bsera )\b(resolvid|conclui|finalizad|fechad|encerrad)\w*"),
        frozenset({"resolvido", "resolvida", "fechado"}),
    ),
    (re.compile(r"\babert[oa]s?\b"), frozenset({"aberto"})),
    (re.compile(r"\bpendentes?\b"), frozenset({"pendente"})),
    (re.compile(r"\bvencid[oa]s?\b"), frozenset({"vencida"})),
    (re.compile(r"\bcancelad[oa]s?\b"), frozenset({"cancelada"})),
)

_SENTENCE = re.compile(r"[.!?;\n]+(?:\s|$)")
# "Sua fatura está vencida" fala do caso do cliente, mesmo sem citar um código.
_ABOUT_THE_CASE = re.compile(r"\b(seu|sua|seus|suas)\b")
_PAID_CLAIM = re.compile(
    r"\b(esta|estao|foi|foram|consta como|constam como|ja|ficou|ficaram)\s+(\w+\s+)?"
    r"(pag[oa]s?|quitad[oa]s?|compensad[oa]s?|liquidad[oa]s?)\b"
    r"|\bpagamentos?\b.{0,30}\b(confirmad|recebid|identificad|registrad|compensad|localizad)\w*"
    r"|\b(confirmamos|recebemos|identificamos|registramos|localizamos)\b.{0,20}\bpagamentos?\b"
    r"|\bdemos baixa\b|\bbaixa\b.{0,10}\b(realizada|efetuada|feita|dada|registrada)\b"
)
# Olha só o entorno: "não há pendências, a fatura está paga" continua sendo uma afirmação.
_NEGATION_WINDOW = 12
_NEGATION = re.compile(r"\b(nao|nem|nenhum|nenhuma|sem)\b")

_INVOICE_STATUSES = {label: status for status, label in INVOICE_STATUS_LABELS.items()}


def _leaves(value: Any, key: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for child_key, child in value.items():
            yield from _leaves(child, child_key)
    elif isinstance(value, list):
        for child in value:
            yield from _leaves(child, key)
    else:
        yield key, value


def _iso_dates(text: str) -> set[tuple[int, int, int]]:
    return {(int(y), int(m), int(d)) for y, m, d in _ISO_DATE.findall(text)}


def _number_of(token: str) -> Decimal:
    """`1850.00`, `1.850,00` e `1850` são o mesmo valor. Três dígitos depois do último separador
    são milhar (`1.850`); qualquer outra quantidade é parte decimal (`12,5`)."""
    separators = [index for index, character in enumerate(token) if character in ".,"]
    if not separators:
        return Decimal(token)
    last = separators[-1]
    only_one_kind = len({token[index] for index in separators}) == 1
    if only_one_kind and len(token) - last - 1 == 3:
        return Decimal(token.replace(".", "").replace(",", ""))
    whole = token[:last].replace(".", "").replace(",", "")
    return Decimal(f"{whole}.{token[last + 1 :]}")


def _without_codes(text: str) -> str:
    return _CODE_TEXT.sub(" ", text)


def _date_is_known(
    year: int | None, month: int, day: int, known_dates: set[tuple[int, int, int]]
) -> bool:
    return any(
        (known_month, known_day) == (month, day) and year in (None, known_year)
        for known_year, known_month, known_day in known_dates
    )


def _problem_with_dates_and_numbers(text: str, evidence: str) -> EvidenceProblem | None:
    text = normalize_text(text)
    known_dates = _iso_dates(evidence)
    for year, month, day in _iso_dates(text):
        if (year, month, day) not in known_dates:
            return EvidenceProblem.DATE
    for day, month, year in _LOCAL_DATE.findall(text):
        full_year = None
        if year:
            full_year = int(year) + 2000 if len(year) == 2 else int(year)
        if not _date_is_known(full_year, int(month), int(day), known_dates):
            return EvidenceProblem.DATE
    for day, month_name, year in _WRITTEN_DATE.findall(text):
        month = _MONTHS.index(month_name) + 1
        if not _date_is_known(int(year) if year else None, month, int(day), known_dates):
            return EvidenceProblem.DATE
    known_numbers = {_number_of(token) for token in _NUMBER.findall(_ISO_DATE.sub(" ", evidence))}
    remaining = _WRITTEN_DATE.sub(" ", _LOCAL_DATE.sub(" ", _ISO_DATE.sub(" ", text)))
    if any(_number_of(token) not in known_numbers for token in _NUMBER.findall(remaining)):
        return EvidenceProblem.NUMBER
    return None


def _text_of(results: Sequence[ToolOutcome]) -> str:
    return " ".join(
        str(value)
        for result in results
        for _, value in _leaves(result.output)
        if isinstance(value, str)
    )


def _problem_with_status(normalized: str, results: Sequence[ToolOutcome]) -> EvidenceProblem | None:
    known: set[str] = set()
    for result in results:
        for key, value in _leaves(result.output):
            if key == "situacao" and isinstance(value, str):
                known.add(value.replace("_", " "))
            if key == "vencida" and value is True:
                known.add("vencida")
    rules = normalize_text(_text_of([r for r in results if r.tool == KNOWLEDGE_TOOL]))
    for sentence in _SENTENCE.split(normalized):
        # "Boletos vencidos têm multa" é regra e pode vir da base. "A FAT-1 está vencida" não pode.
        states_a_rule = not codes_in(sentence) and not _ABOUT_THE_CASE.search(sentence)
        text = sentence
        for pattern, accepted in _STATUS_TERMS:
            if (
                pattern.search(text)
                and not accepted & known
                and not (states_a_rule and pattern.search(rules))
            ):
                return EvidenceProblem.STATUS
            # Termo conferido sai do texto: o "aberto" de "em aberto" não é um chamado aberto.
            text = pattern.sub(" ", text)
    return None


def _paid_claim_is_unproven(
    answer: str, results: Sequence[ToolOutcome], customer_id: uuid.UUID
) -> bool:
    consulted = {
        result.output["fatura"]: InvoiceFacts(
            result.output["fatura"], customer_id, _INVOICE_STATUSES[result.output["situacao"]]
        )
        for result in results
        if result.tool == "consultar_pagamento"
    }
    for sentence in _SENTENCE.split(normalize_text(answer)):
        for claim in _PAID_CLAIM.finditer(sentence):
            around = sentence[max(0, claim.start() - _NEGATION_WINDOW) : claim.end()]
            if _NEGATION.search(around):
                continue
            cited = sorted(c for c in codes_in(sentence) if c.startswith("FAT-"))
            invoices: list[str | None] = [*cited] or [None]
            for code in invoices:
                verdict = decide_paid_claim(code, consulted, customer_id)
                if verdict.decision is PolicyDecision.DENY:
                    return True
    return False


def verify_answer(
    answer: str,
    *,
    message: str,
    results: Sequence[ToolOutcome],
    customer_id: uuid.UUID,
) -> EvidenceProblem | None:
    """Devolve o problema encontrado, ou `None`. Só o que deu certo conta como evidência: um
    resultado de erro ou uma recusa não prova nada."""
    proven = [result for result in results if result.status is StepStatus.OK]
    # Um código escrito num documento da base não prova que o chamado ou a fatura existem.
    facts = _text_of([result for result in proven if result.tool != KNOWLEDGE_TOOL])
    if not codes_in(answer) <= codes_in(facts) | codes_in(message):
        return EvidenceProblem.CODE
    evidence = _text_of(proven)
    problem = _problem_with_dates_and_numbers(_without_codes(answer), _without_codes(evidence))
    if problem is not None:
        return problem
    if _paid_claim_is_unproven(answer, proven, customer_id):
        return EvidenceProblem.PAID_CLAIM
    return _problem_with_status(normalize_text(answer), proven)
