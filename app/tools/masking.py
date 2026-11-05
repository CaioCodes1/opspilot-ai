"""Mascara o contato antes de ele chegar ao modelo.

O prompt pode vazar, e o modelo pode ser manipulado (`docs/spike.md`). O que não entrou no
contexto dele não tem como sair: para saber a quem a fatura pertence, ele não precisa do
e-mail inteiro.
"""


def mask_name(name: str) -> str:
    first, *others = name.split()
    return f"{first} {others[-1][0]}." if others else first


def mask_email(email: str) -> str:
    local, _, domain = email.partition("@")
    return f"{local[:1]}***@{domain}"


def mask_phone(phone: str) -> str:
    digits = [character for character in phone if character.isdigit()]
    return "***" + "".join(digits[-4:])
