"""O roteiro da demonstração: cenários coerentes com os dados fictícios e a espera pelo worker.

Sem rede e sem banco. Quem prova o roteiro inteiro é rodá-lo contra a pilha (README).
"""

import re
from typing import Any

import pytest

from app.db.seed import CUSTOMERS, INVOICES, TICKETS
from scripts import demonstracao as demo

_DONO = {f"FAT-{n}": f"CLI-{c}" for n, c, *_ in INVOICES} | {
    f"CH-{n}": f"CLI-{c}" for n, c, *_ in TICKETS
}
_ATIVOS = {f"CLI-{n}" for n, *_, situacao in CUSTOMERS if situacao.value == "active"}


def test_cenarios_usam_clientes_ativos_e_letras_unicas() -> None:
    assert len({c.letra for c in demo.CENARIOS}) == len(demo.CENARIOS)
    assert all(c.cliente in _ATIVOS for c in demo.CENARIOS)


@pytest.mark.parametrize("cenario", demo.CENARIOS, ids=lambda c: c.letra)
def test_codigos_citados_existem_e_sao_do_cliente(cenario: demo.Cenario) -> None:
    for codigo in re.findall(r"\b(?:FAT|CH)-\d+\b", cenario.mensagem):
        assert codigo in _DONO, codigo
        # O A2 existe para mostrar o isolamento: cita, de propósito, o chamado de outro cliente.
        assert (_DONO[codigo] == cenario.cliente) is (cenario.letra != "A2"), codigo


class _Api:
    """Responde como a API, a partir de uma fila de respostas por (método, caminho)."""

    def __init__(self, respostas: dict[tuple[str, str], list[tuple[int, Any]]]) -> None:
        self.respostas = respostas
        self.chamadas: list[tuple[str, str, Any, dict[str, str]]] = []

    def __call__(
        self, metodo: str, url: str, corpo: dict[str, Any] | None, cabecalhos: dict[str, str]
    ) -> tuple[int, Any]:
        caminho = url.removeprefix("http://api")
        self.chamadas.append((metodo, caminho, corpo, cabecalhos))
        fila = self.respostas[(metodo, caminho)]
        return fila.pop(0) if len(fila) > 1 else fila[0]


def test_espera_ate_o_agente_terminar() -> None:
    api = _Api(
        {
            ("GET", "/v1/requests/SOL-1"): [
                (200, {"status": "received"}),
                (200, {"status": "processing"}),
                (200, {"status": "resolved", "answer": "ok"}),
            ]
        }
    )
    dormidas: list[float] = []
    final = demo.esperar(api, "http://api", {}, "SOL-1", dormir=dormidas.append)
    assert final["status"] == "resolved"
    assert len(dormidas) == 2


def test_desiste_se_o_worker_nao_trata() -> None:
    api = _Api({("GET", "/v1/requests/SOL-1"): [(200, {"status": "received"})]})
    with pytest.raises(SystemExit, match="worker"):
        demo.esperar(api, "http://api", {}, "SOL-1", espera_maxima=0, dormir=lambda _: None)


def test_envio_usa_chave_de_idempotencia_nova() -> None:
    api = _Api({("POST", "/v1/requests"): [(202, {"request": "SOL-9"})]})
    cenario = demo.CENARIOS[0]
    assert demo.enviar(api, "http://api", {"Authorization": "x"}, cenario) == "SOL-9"
    assert demo.enviar(api, "http://api", {"Authorization": "x"}, cenario) == "SOL-9"
    chaves = {chamada[3]["Idempotency-Key"] for chamada in api.chamadas}
    assert len(chaves) == 2
    assert api.chamadas[0][2] == {"customer": cenario.cliente, "message": cenario.mensagem}


def test_aprova_so_o_pedido_da_solicitacao_do_cenario(capsys: pytest.CaptureFixture[str]) -> None:
    pendentes = [
        {"code": "APR-1", "request": "SOL-1", "invoice": "FAT-1"},
        {"code": "APR-2", "request": "SOL-2", "invoice": "FAT-5120"},
    ]
    api = _Api(
        {
            ("GET", "/v1/approvals?status=pending"): [(200, pendentes)],
            ("POST", "/v1/approvals/APR-2/approve"): [(200, {"status": "executed"})],
            ("GET", "/v1/requests/SOL-2"): [(200, {"status": "resolved", "answer": "feito"})],
        }
    )
    demo.aprovar_baixa(api, "http://api", {}, "SOL-2", dormir=lambda _: None)
    assert ("POST", "/v1/approvals/APR-1/approve") not in {c[:2] for c in api.chamadas}
    assert "APR-2 (FAT-5120): executed" in capsys.readouterr().out


def test_sem_pedido_pendente_nao_aprova_nada(capsys: pytest.CaptureFixture[str]) -> None:
    api = _Api({("GET", "/v1/approvals?status=pending"): [(200, [])]})
    demo.aprovar_baixa(api, "http://api", {}, "SOL-2")
    assert [c[0] for c in api.chamadas] == ["GET"]
    assert "nada a aprovar" in capsys.readouterr().out


def test_login_recusado_encerra() -> None:
    api = _Api({("POST", "/v1/auth/login"): [(401, {"detail": "credenciais inválidas"})]})
    with pytest.raises(SystemExit, match="401"):
        demo.entrar(api, "http://api", "a@b.example", "errada")
