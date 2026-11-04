"""A validação da trilha. Nada aqui chega ao banco: a conexão falsa acusaria se chegasse."""

import inspect
from unittest.mock import MagicMock

import pytest

from app.domain.access import Actor
from app.domain.enums import ActorType, AuditAction
from app.services.audit import AuditRejectedError, record_action

ATOR = Actor(ActorType.USER, "USU-1")


def _gravar(conexao: MagicMock, **extras: object) -> None:
    valores = {
        "actor": ATOR,
        "action": AuditAction.LOGIN_FAILED,
        "entity_type": "user",
        "entity_id": "USU-1",
        **extras,
    }
    record_action(conexao, **valores)


def test_autor_e_obrigatorio_e_so_por_nome() -> None:
    parametro = inspect.signature(record_action).parameters["actor"]
    assert parametro.default is inspect.Parameter.empty
    assert parametro.kind is inspect.Parameter.KEYWORD_ONLY
    with pytest.raises(TypeError):
        record_action(  # type: ignore[call-arg]
            MagicMock(), action=AuditAction.LOGIN_FAILED, entity_type="user", entity_id="1"
        )


@pytest.mark.parametrize(
    "valor",
    [
        "alguem@exemplo.example",
        "uma frase com espaços",
        "Senha123",
        "$argon2id$v=19$m=65536",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1In0.abc",
        "opk_AbCdEf",
        "nul\x00",
        "+55 11 90000-0000",
        "x" * 65,
        "",
    ],
    ids=[
        "email",
        "frase",
        "maiuscula",
        "hash",
        "jwt",
        "chave",
        "nul",
        "telefone",
        "longo",
        "vazio",
    ],
)
def test_texto_com_cara_de_dado_sensivel_nao_entra(valor: str) -> None:
    conexao = MagicMock()
    with pytest.raises(AuditRejectedError):
        _gravar(conexao, details={"reason": valor})
    with pytest.raises(AuditRejectedError):
        _gravar(conexao, details={"scopes": ["requests:read", valor]})
    conexao.execute.assert_not_called()


@pytest.mark.parametrize(
    "chave", ["email", "password", "senha", "token", "api_key", "cpf", "nome", "mensagem"]
)
def test_chave_fora_da_lista_nao_entra_mesmo_com_valor_inocente(chave: str) -> None:
    conexao = MagicMock()
    with pytest.raises(AuditRejectedError):
        _gravar(conexao, details={chave: "x"})
    conexao.execute.assert_not_called()


@pytest.mark.parametrize("valor", [{"aninhado": "x"}, None, 1.5, object()])
def test_tipo_fora_do_permitido_nao_entra(valor: object) -> None:
    conexao = MagicMock()
    with pytest.raises(AuditRejectedError):
        _gravar(conexao, details={"reason": valor})
    conexao.execute.assert_not_called()


@pytest.mark.parametrize(
    "campos",
    [
        {"entity_type": "User Name"},
        {"entity_type": ""},
        {"entity_id": "alguem@exemplo.example"},
        {"entity_id": "x" * 65},
        {"entity_id": ""},
    ],
)
def test_entidade_fora_do_formato_nao_entra(campos: dict[str, str]) -> None:
    conexao = MagicMock()
    with pytest.raises(AuditRejectedError):
        _gravar(conexao, **campos)
    conexao.execute.assert_not_called()


def test_acao_precisa_ser_do_catalogo() -> None:
    conexao = MagicMock()
    with pytest.raises(ValueError, match="acao-inventada"):
        _gravar(conexao, action="acao-inventada")
    conexao.execute.assert_not_called()


@pytest.mark.parametrize(
    "identificador",
    ["alguem@exemplo.example", "duas palavras", "", "x" * 129, "nul\x00", "José"],
)
def test_autor_com_identificador_invalido_nem_existe(identificador: str) -> None:
    with pytest.raises(ValueError, match="autor"):
        Actor(ActorType.USER, identificador)


def test_valores_validos_chegam_ao_banco() -> None:
    conexao = MagicMock()
    _gravar(
        conexao,
        details={"reason": "wrong_password", "scopes": ["requests:read"], "role": "admin"},
    )
    conexao.execute.assert_called_once()
