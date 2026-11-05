import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import date
from functools import cache
from typing import Any

import pytest
from alembic import command
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, make_url, text
from sqlalchemy.dialects.postgresql import insert

from app.api.access import CurrentPrincipal, requires
from app.core.config import Settings
from app.core.security import hash_password, issue_access_token
from app.db.base import APP_ROLE
from app.db.migrate import alembic_config, enable_app_role
from app.db.models import User
from app.db.seed import seed
from app.domain.enums import Permission, UserRole
from app.main import create_app
from app.tools.context import RunContext
from tests.conftest import JWT_SECRET

APP_PASSWORD = "senha-do-papel-de-teste"
SEED_DATE = date(2026, 11, 4)
USER_PASSWORD = "senha-de-teste-correta"


@dataclass(frozen=True)
class UsuarioDeTeste:
    number: int
    email: str
    role: UserRole
    is_active: bool = True

    @property
    def code(self) -> str:
        return f"USU-{self.number}"


OPERADOR = UsuarioDeTeste(9001, "operador@teste.example", UserRole.OPERATOR)
APROVADOR = UsuarioDeTeste(9002, "aprovador@teste.example", UserRole.FINANCIAL_APPROVER)
LEITOR = UsuarioDeTeste(9003, "leitor@teste.example", UserRole.VIEWER)
ADMIN = UsuarioDeTeste(9004, "admin@teste.example", UserRole.ADMIN)
INATIVO = UsuarioDeTeste(9005, "inativo@teste.example", UserRole.ADMIN, is_active=False)
# Só para o teste que troca o papel no meio do caminho: nenhum outro depende dele.
MUTAVEL = UsuarioDeTeste(9006, "mutavel@teste.example", UserRole.ADMIN)

POR_PAPEL = {user.role: user for user in (OPERADOR, APROVADOR, LEITOR, ADMIN)}


@cache
def _password_hash() -> str:
    # Argon2 custa caro de propósito: os usuários de teste compartilham um hash só.
    return hash_password(USER_PASSWORD)


def prepare_database(admin_url: str) -> None:
    """Sobe do zero. Roda de novo depois do teste que desfaz as migrações."""
    command.upgrade(alembic_config(admin_url), "head")
    enable_app_role(admin_url, APP_PASSWORD)
    engine = create_engine(admin_url)
    seed(engine, SEED_DATE)
    with engine.begin() as connection:
        connection.execute(
            insert(User)
            .values(
                [
                    {
                        "number": user.number,
                        "email": user.email,
                        "name": "Pessoa de Teste",
                        "password_hash": _password_hash(),
                        "role": user.role,
                        "is_active": user.is_active,
                    }
                    for user in (OPERADOR, APROVADOR, LEITOR, ADMIN, INATIVO, MUTAVEL)
                ]
            )
            .on_conflict_do_nothing(index_elements=["number"])
        )
    engine.dispose()


@pytest.fixture(scope="session")
def app_database_url(test_database_url: str) -> str:
    command.downgrade(alembic_config(test_database_url), "base")
    prepare_database(test_database_url)
    return (
        make_url(test_database_url)
        .set(username=APP_ROLE, password=APP_PASSWORD)
        .render_as_string(hide_password=False)
    )


@pytest.fixture(scope="session")
def admin_engine(test_database_url: str, app_database_url: str) -> Iterator[Engine]:
    engine = create_engine(test_database_url)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def app_engine(app_database_url: str) -> Iterator[Engine]:
    engine = create_engine(app_database_url)
    yield engine
    engine.dispose()


def _rolled_back(engine: Engine) -> Iterator[Connection]:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def app_conn(app_engine: Engine) -> Iterator[Connection]:
    """Conexão com as permissões reais da API. Nada do teste fica gravado."""
    yield from _rolled_back(app_engine)


@pytest.fixture
def admin_conn(admin_engine: Engine) -> Iterator[Connection]:
    """Conexão de dono do banco, para provar o que vale até para ele."""
    yield from _rolled_back(admin_engine)


CriarCaso = Callable[..., RunContext]


@pytest.fixture
def caso(admin_engine: Engine) -> CriarCaso:
    """Uma solicitação e uma execução de verdade, gravadas, como o worker as receberá."""

    def _criar(mensagem: str = "Olá", cliente: int = 1001) -> RunContext:
        with admin_engine.begin() as conexao:
            linha = conexao.execute(
                text(
                    "INSERT INTO requests "
                    "(customer_id, channel, message, idempotency_key, payload_hash, status) "
                    "SELECT id, 'api', :m, :k, 'hash', 'processing' FROM customers "
                    "WHERE number = :c RETURNING id, customer_id"
                ),
                {"m": mensagem, "k": uuid.uuid4().hex, "c": cliente},
            ).one()
            execucao = conexao.execute(
                text(
                    "INSERT INTO agent_runs (request_id, status) "
                    "VALUES (:r, 'running') RETURNING id"
                ),
                {"r": linha.id},
            ).scalar_one()
        return RunContext(
            customer_id=linha.customer_id, request_id=linha.id, run_id=execucao, message=mensagem
        )

    return _criar


def estado_da_fatura(engine: Engine, codigo: str) -> tuple[Any, ...]:
    with engine.connect() as conexao:
        return tuple(
            conexao.execute(
                text("SELECT status, amount, paid_at, updated_at FROM invoices WHERE code = :c"),
                {"c": codigo},
            ).one()
        )


def rota_da_sonda(permissao: Permission) -> str:
    return f"/sonda/{permissao.value.replace(':', '-')}"


def _com_sondas(app: FastAPI) -> FastAPI:
    """Uma rota real por permissão, passando pela guarda real. As rotas que usarão a maioria
    delas nascem nas próximas etapas; a regra de acesso precisa estar provada desde já."""
    router = APIRouter()

    def _sonda(permissao: Permission) -> None:
        # `def`, não `async def`: roda no threadpool, onde um ContextVar perderia o valor.
        @requires(permissao)
        def endpoint(principal: CurrentPrincipal) -> dict[str, str]:
            return {"actor_id": principal.actor.id}

        router.add_api_route(rota_da_sonda(permissao), endpoint)

    for permissao in Permission:
        _sonda(permissao)
    app.include_router(router)
    return app


@pytest.fixture
def api_settings(app_database_url: str) -> Settings:
    return Settings(
        _env_file=None,
        database_url=app_database_url,
        jwt_secret=JWT_SECRET,
        environment="test",
    )


@pytest.fixture
def client(api_settings: Settings) -> Iterator[TestClient]:
    """A API de verdade, com o papel sem superusuário e o banco real."""
    with TestClient(_com_sondas(create_app(api_settings))) as test_client:
        yield test_client


@pytest.fixture
def auth_header(api_settings: Settings):  # type: ignore[no-untyped-def]
    def _header(user: UsuarioDeTeste) -> dict[str, str]:
        return {"Authorization": f"Bearer {issue_access_token(user.code, api_settings)}"}

    return _header


@pytest.fixture
def criar_chave(client: TestClient, auth_header):  # type: ignore[no-untyped-def]
    """Cria uma chave pela rota real, como o administrador faria."""

    def _criar(*escopos: str, nome: str = "chave de teste") -> dict[str, object]:
        resposta = client.post(
            "/v1/api-keys", json={"name": nome, "scopes": escopos}, headers=auth_header(ADMIN)
        )
        assert resposta.status_code == 201, resposta.text
        return resposta.json()

    return _criar
