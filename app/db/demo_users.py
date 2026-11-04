"""Cria um usuário de demonstração por papel, com senha aleatória.

    python -m app.db.demo_users
    python -m app.db.demo_users --redefinir-senhas

A senha é gerada na hora, aparece uma única vez no terminal e só o hash vai para o banco:
nenhuma senha fica no repositório. Usa a credencial de dono, porque a API só lê `users`.
Rodar de novo não duplica nada nem troca senha, a não ser com `--redefinir-senhas`.
"""

import argparse
import secrets
from dataclasses import dataclass

from sqlalchemy import Engine, create_engine, insert, select, update

from app.core.config import MigrationSettings
from app.core.security import hash_password
from app.db.models import User
from app.domain.access import SYSTEM_ACTOR
from app.domain.enums import AuditAction, UserRole
from app.services.audit import record_action

# Domínio .example é reservado: nunca entrega a ninguém.
DEMO_USERS = [
    (UserRole.OPERATOR, "operador@opspilot.example", "Olívia Operadora"),
    (UserRole.FINANCIAL_APPROVER, "aprovador@opspilot.example", "Artur Aprovador"),
    (UserRole.VIEWER, "leitor@opspilot.example", "Lívia Leitora"),
    (UserRole.ADMIN, "admin@opspilot.example", "Ada Administradora"),
]


@dataclass(frozen=True, slots=True)
class DemoUser:
    email: str
    role: UserRole
    # None: o usuário já existia e a senha não mudou.
    password: str | None


def ensure_demo_users(engine: Engine, *, reset_passwords: bool = False) -> list[DemoUser]:
    result = []
    with engine.begin() as connection:
        for role, email, name in DEMO_USERS:
            code = connection.execute(select(User.code).where(User.email == email)).scalar()
            if code is not None and not reset_passwords:
                result.append(DemoUser(email, role, None))
                continue
            password = secrets.token_urlsafe(18)
            password_hash = hash_password(password)
            if code is None:
                code = connection.execute(
                    insert(User)
                    .values(email=email, name=name, role=role, password_hash=password_hash)
                    .returning(User.code)
                ).scalar_one()
                action = AuditAction.USER_CREATED
            else:
                connection.execute(
                    update(User).where(User.code == code).values(password_hash=password_hash)
                )
                action = AuditAction.USER_PASSWORD_RESET
            record_action(
                connection,
                actor=SYSTEM_ACTOR,
                action=action,
                entity_type="user",
                entity_id=code,
                details={"role": role.value},
            )
            result.append(DemoUser(email, role, password))
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Cria os usuários de demonstração.")
    parser.add_argument("--redefinir-senhas", action="store_true")
    arguments = parser.parse_args()

    settings = MigrationSettings()
    if settings.environment == "production":
        raise SystemExit("os usuários de demonstração não podem ser criados em produção")
    engine = create_engine(settings.migration_database_url.get_secret_value())
    try:
        users = ensure_demo_users(engine, reset_passwords=arguments.redefinir_senhas)
    finally:
        engine.dispose()
    for user in users:
        shown = user.password or "(já existia; senha mantida)"
        print(f"{user.role.value:<20} {user.email:<32} {shown}")


if __name__ == "__main__":
    main()
