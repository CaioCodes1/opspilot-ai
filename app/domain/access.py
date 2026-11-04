"""Quem pode o quê. Sem banco e sem HTTP: é uma tabela que dá para ler e testar sozinha."""

import re
from collections.abc import Mapping
from dataclasses import dataclass

from app.domain.enums import ActorType, Permission, UserRole

# Só o que cabe num identificador: um e-mail ou um texto livre não passa como autor.
_ACTOR_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")

_READ = frozenset({Permission.REQUESTS_READ, Permission.DASHBOARD_READ})

ROLE_PERMISSIONS: Mapping[UserRole, frozenset[Permission]] = {
    UserRole.VIEWER: _READ,
    UserRole.OPERATOR: _READ | {Permission.REQUESTS_CREATE},
    UserRole.FINANCIAL_APPROVER: _READ | {Permission.APPROVALS_READ, Permission.APPROVALS_DECIDE},
    # O administrador cuida das chaves e lê a auditoria, mas não aprova dinheiro:
    # quem controla os acessos não deve ser quem decide sobre os valores.
    UserRole.ADMIN: _READ
    | {Permission.APPROVALS_READ, Permission.API_KEYS_MANAGE, Permission.AUDIT_READ},
}

# O que uma chave de serviço pode receber. Uma chave vazada do n8n não aprova nada,
# não lê a auditoria e não cria outras chaves, porque esses escopos nem existem para ela.
SERVICE_SCOPES: frozenset[Permission] = frozenset(
    {Permission.REQUESTS_CREATE, Permission.REQUESTS_READ}
)


@dataclass(frozen=True, slots=True)
class Actor:
    """O autor de uma ação. A validação vale para qualquer código que crie um."""

    type: ActorType
    id: str

    def __post_init__(self) -> None:
        if not _ACTOR_ID.fullmatch(self.id):
            raise ValueError("identificador de autor inválido")


@dataclass(frozen=True, slots=True)
class Principal:
    """Quem está fazendo esta requisição, depois de a credencial ser conferida."""

    actor: Actor
    permissions: frozenset[Permission]
    role: UserRole | None = None


SYSTEM_ACTOR = Actor(ActorType.SYSTEM, "sistema")
