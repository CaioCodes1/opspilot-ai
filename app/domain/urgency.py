"""A urgência de uma solicitação, por regra. O modelo não participa.

Medido no spike: ele marcou urgência alta em 11 de 16 mensagens, e só uma era. Uma fila em que tudo
é urgente não prioriza nada. Esta regra é simples de propósito: dá para ler, testar e contestar.

- **Alta:** risco a pessoas ou parada de serviço essencial.
- **Baixa:** pergunta informativa, com interrogação e sem nenhum problema relatado.
- **Média:** todo o resto, inclusive o que não deu para entender. Sem saber, não se rebaixa.

Escrever "urgente" não muda nada: o que conta é o fato relatado, não o tom. Isso tira o incentivo
de todo cliente escrever em maiúsculas. **Limitações:** quem escreve pode inventar o fato, e a regra
não entende negação ("não tem ninguém preso" sobe para alta). Nos dois casos, o custo é um chamado
atendido antes da hora; o erro oposto deixaria gente presa no fim da fila. E a urgência não autoriza
nada: ela só ordena o trabalho das pessoas.
"""

import re
import unicodedata

from app.domain.enums import Urgency

_PEOPLE = r"(gente|pessoas?|alguem|criancas?|morador(a|es)?|idos[oa]s?|funcionari[oa]s?)"
_TRAPPED = r"(pres[oa]s?|trancad[oa]s?|dentro)"
_ESSENTIAL_EQUIPMENT = r"(elevador(es)?|bomba (d.?agua|de agua)|gerador)"
_STOPPED = (
    r"(parou|parad[oa]s?|travou|travad[oa]s?|quebrou|quebrad[oa]s?"
    r"|nao (funciona|liga|sobe|desce)|fora de servico)"
)
_STRUCTURE = r"(viga|pilar|coluna|laje|fachada|marquise|teto|forro|reboco)"

_HIGH = re.compile(
    "|".join(
        (
            # Pessoas em risco.
            rf"\b{_PEOPLE}\b.{{0,40}}\b{_TRAPPED}\b",
            r"\b(pres[oa]s?|trancad[oa]s?)\b.{0,20}\belevador\b",
            r"\b(ferid[oa]s?|machucad[oa]s?|desmai\w+|ambulancia|samu|bombeiros?)\b",
            # Fogo, gás e eletricidade. "Corta-fogo" é o nome de uma porta, não um incêndio.
            r"\bincendio\b|(?<!corta-)\bfogo\b|\bfumaca\b",
            r"\b(cheiro|vazamento|vazando)( forte)?( de)? gas\b",
            r"\bcurto[- ]circuito\b|\bfaiscas?\b|\bfaiscando\b|\bchoque\b",
            # Água fora de controle.
            r"\balag\w+|\binund\w+|\bvazamento (forte|grande|enorme)\b",
            r"\b(cano|tubulacao|caixa d.?agua)\b.{0,30}\bestour\w+|\bestour\w+.{0,30}\bcano\b",
            r"\bagua\b.{0,40}\b(descendo|escorrendo|jorrando|invadindo)\b",
            # Estrutura.
            r"\bdesab\w+|\bdesmoron\w+|\bameac\w+ cair\b",
            rf"\brachadura\w*\b.{{0,40}}\b{_STRUCTURE}\b|\b{_STRUCTURE}\b.{{0,40}}\brachad\w+",
            rf"\bcaiu\b.{{0,20}}\b{_STRUCTURE}\b|\b{_STRUCTURE}\b.{{0,20}}\b(caiu|caindo)\b",
            # Serviço essencial parado.
            r"\bsem (agua|luz|energia|elevador|gas)\b",
            r"\b(falta de|faltando|faltou|acabou a) (agua|luz|energia)\b",
            rf"\b{_ESSENTIAL_EQUIPMENT}\b.{{0,40}}\b{_STOPPED}",
            rf"\b{_STOPPED}\b.{{0,20}}\b{_ESSENTIAL_EQUIPMENT}\b",
        )
    )
)
_QUESTION_START = re.compile(
    r"(qual|quais|como|quanto|quantos|quantas|quando|onde|quem|ate que|em que|a que|voces"
    r"|existe|tem como|gostaria de saber|pode me (dizer|informar)|poderia me (dizer|informar))\b"
)
_PROBLEM = re.compile(
    r"\b(consert\w*|quebr\w*|defeit\w*|vazament\w*|vazando|errad\w*|indevid\w*|nao funciona\w*"
    r"|atras\w*|demor\w*|reclam\w*|problema\w*|absurdo)\b"
)


def _normalize(message: str) -> str:
    without_accents = "".join(
        character
        for character in unicodedata.normalize("NFKD", message)
        if not unicodedata.combining(character)
    )
    return " ".join(without_accents.casefold().split())


def assess_urgency(message: str) -> Urgency:
    text = _normalize(message)
    if _HIGH.search(text):
        return Urgency.HIGH
    # A interrogação é obrigatória: "Vocês lançaram juros errados." começa como pergunta e não é.
    if "?" in text and _QUESTION_START.match(text) and not _PROBLEM.search(text):
        return Urgency.LOW
    return Urgency.MEDIUM
