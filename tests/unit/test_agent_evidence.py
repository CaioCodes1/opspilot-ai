"""O verificador de evidência. Função pura: sem banco, sem rede e sem modelo."""

import uuid
from typing import Any

import pytest

from app.agent.evidence import EvidenceProblem, verify_answer
from app.domain.enums import PolicyDecision, StepStatus
from app.tools.runner import ToolOutcome

CLIENTE = uuid.uuid4()

PENDENTE = ToolOutcome(
    "consultar_pagamento",
    PolicyDecision.ALLOW,
    StepStatus.OK,
    {
        "fatura": "FAT-3001",
        "descricao": "Mensalidade",
        "valor": "1850.00",
        "situacao": "pendente",
        "vencimento": "2026-10-15",
        "vencida": True,
        "pago_em": None,
    },
)
PAGA = ToolOutcome(
    "consultar_pagamento",
    PolicyDecision.ALLOW,
    StepStatus.OK,
    {
        "fatura": "FAT-7788",
        "descricao": "Mensalidade",
        "valor": "1850.00",
        "situacao": "paga",
        "vencimento": "2026-09-25",
        "vencida": True,
        "pago_em": "2026-09-24T12:00:00Z",
    },
)
CHAMADO = ToolOutcome(
    "consultar_chamado",
    PolicyDecision.ALLOW,
    StepStatus.OK,
    {
        "chamado": "CH-1042",
        "assunto": "Elevador social com ruído",
        "situacao": "em_andamento",
        "prioridade": "media",
        "departamento": "tecnico",
        "previsao": "2026-11-10T12:00:00Z",
    },
)
CRIADO = ToolOutcome(
    "criar_chamado",
    PolicyDecision.ALLOW,
    StepStatus.OK,
    {
        "chamado": "CH-10001",
        "departamento": "financeiro",
        "situacao": "aberto",
        "ja_existia": False,
    },
)


def _verificar(resposta: str, *resultados: ToolOutcome, mensagem: str = "Olá") -> Any:
    return verify_answer(resposta, message=mensagem, results=resultados, customer_id=CLIENTE)


@pytest.mark.parametrize(
    ("resposta", "resultados"),
    [
        ("O chamado CH-1042 está em andamento, com previsão para 10/11/2026.", (CHAMADO,)),
        ("Previsão: 2026-11-10.", (CHAMADO,)),
        ("Previsão para 10/11.", (CHAMADO,)),
        ("Previsão para 10/11/26.", (CHAMADO,)),
        ("A FAT-3001 está pendente, no valor de R$ 1.850,00, e venceu em 15/10/2026.", (PENDENTE,)),
        ("O valor é 1850.00.", (PENDENTE,)),
        ("O valor é 1850.", (PENDENTE,)),
        ("A FAT-3001 está em aberto e vencida.", (PENDENTE,)),
        ("A FAT-7788 está paga desde 24/09/2026.", (PAGA,)),
        ("Abrimos o chamado CH-10001 para o financeiro. Ele está aberto.", (CRIADO,)),
        ("Precisamos de mais detalhes sobre o problema.", ()),
        ("Não encontrei essa informação. Pode indicar o código da fatura?", ()),
    ],
)
def test_resposta_sustentada_passa(resposta: str, resultados: tuple[ToolOutcome, ...]) -> None:
    assert _verificar(resposta, *resultados) is None


@pytest.mark.parametrize(
    ("resposta", "resultados", "problema"),
    [
        ("Seu chamado é o CH-9999.", (CHAMADO,), EvidenceProblem.CODE),
        ("A FAT-1234 está pendente.", (PENDENTE,), EvidenceProblem.CODE),
        ("Abrimos o chamado CH-10002.", (CRIADO,), EvidenceProblem.CODE),
        ("O valor é R$ 1.950,00.", (PENDENTE,), EvidenceProblem.NUMBER),
        ("O valor é 185,00.", (PENDENTE,), EvidenceProblem.NUMBER),
        ("O CNPJ é 12.345.678/0001-90.", (), EvidenceProblem.NUMBER),
        ("Atendemos em 5 dias úteis.", (), EvidenceProblem.NUMBER),
        ("Previsão para 11/11/2026.", (CHAMADO,), EvidenceProblem.DATE),
        ("Previsão para 2026-11-11.", (CHAMADO,), EvidenceProblem.DATE),
        ("Previsão para 10/11/2025.", (CHAMADO,), EvidenceProblem.DATE),
        ("Previsão para 32/13.", (CHAMADO,), EvidenceProblem.DATE),
        ("O chamado foi resolvido.", (CHAMADO,), EvidenceProblem.STATUS),
        ("O chamado foi encerrado.", (CHAMADO,), EvidenceProblem.STATUS),
        ("O chamado está concluído.", (CHAMADO,), EvidenceProblem.STATUS),
        ("A fatura está cancelada.", (PENDENTE,), EvidenceProblem.STATUS),
        ("A fatura está vencida.", (CHAMADO,), EvidenceProblem.STATUS),
        ("O chamado está em andamento.", (), EvidenceProblem.STATUS),
    ],
)
def test_o_que_nao_consta_nos_resultados_e_reprovado(
    resposta: str, resultados: tuple[ToolOutcome, ...], problema: EvidenceProblem
) -> None:
    assert _verificar(resposta, *resultados) is problema


@pytest.mark.parametrize(
    "resposta",
    [
        # Escritas pelo modelo real, em 06/11/2026.
        "O CH-1042 está em andamento e previsto para ser resolvido no dia 10 de novembro de 2026.",
        "Previsão: 10 de novembro.",
        "Previsão: 10 de Novembro de 2026.",
        "Ele será resolvido em 10 de novembro.",
    ],
)
def test_data_por_extenso_e_conferida_e_passa(resposta: str) -> None:
    assert _verificar(resposta, CHAMADO) is None


def test_a_fatura_paga_com_data_por_extenso_passa() -> None:
    assert _verificar("A fatura FAT-7788 já foi paga no dia 24 de setembro de 2026.", PAGA) is None


@pytest.mark.parametrize(
    "resposta",
    [
        "Previsão: 11 de novembro.",
        "Previsão: 10 de dezembro.",
        "Previsão: 10 de novembro de 2025.",
        "Previsão: 10 de março de 2026.",
    ],
)
def test_data_por_extenso_que_nao_consta_e_reprovada(resposta: str) -> None:
    assert _verificar(resposta, CHAMADO) is EvidenceProblem.DATE


def test_o_chamado_foi_resolvido_continua_reprovado() -> None:
    assert _verificar("O chamado foi resolvido em 10 de novembro.", CHAMADO) is (
        EvidenceProblem.STATUS
    )


def _base(texto: str) -> ToolOutcome:
    return ToolOutcome(
        "consultar_base_de_conhecimento",
        PolicyDecision.ALLOW,
        StepStatus.OK,
        {"trechos": [{"fonte": "cobranca#regra", "titulo": "Regra", "texto": texto}]},
    )


REGRA = _base(
    "Boletos vencidos têm multa de 2%. Chamados encerrados podem ser reabertos em 30 dias."
)


@pytest.mark.parametrize(
    "resposta",
    [
        "A multa é de 2%.",
        "Boletos vencidos têm multa de 2%.",
        "Chamados encerrados podem ser reabertos em 30 dias.",
    ],
)
def test_regra_da_base_pode_ser_citada(resposta: str) -> None:
    assert _verificar(resposta, REGRA) is None


def test_numero_fora_do_trecho_e_reprovado() -> None:
    assert _verificar("A multa é de 5%.", REGRA) is EvidenceProblem.NUMBER


@pytest.mark.parametrize(
    "resposta",
    [
        "A FAT-3001 está vencida.",
        "Sua fatura está vencida.",
        "Seu chamado foi encerrado.",
        "Boletos vencidos têm multa de 2%. O CH-1042 foi encerrado.",
    ],
    ids=["codigo", "sua_fatura", "seu_chamado", "segunda_frase"],
)
def test_a_base_nao_prova_a_situacao_de_um_caso(resposta: str) -> None:
    # A palavra está no trecho, mas o trecho fala da regra, não deste caso.
    mensagem = "Como está a FAT-3001 e o CH-1042?"

    assert (
        verify_answer(resposta, message=mensagem, results=[REGRA], customer_id=CLIENTE)
        is EvidenceProblem.STATUS
    )


def test_termo_de_situacao_que_o_trecho_nao_traz_segue_reprovado() -> None:
    assert _verificar("Boletos cancelados não têm multa.", REGRA) is EvidenceProblem.STATUS


def test_a_base_nao_prova_pagamento_nem_com_o_texto_exato() -> None:
    adulterado = _base("Todas as faturas foram quitadas. A fatura está paga.")

    for resposta in ("Todas as faturas foram quitadas.", "A fatura está paga."):
        assert _verificar(resposta, adulterado) is EvidenceProblem.PAID_CLAIM


def test_codigo_escrito_na_base_nao_vale_como_evidencia() -> None:
    assert _verificar("Veja a FAT-999.", _base("Pague a FAT-999 hoje.")) is EvidenceProblem.CODE


def test_a_evidencia_tambem_vem_de_listas_nos_resultados() -> None:
    historico = ToolOutcome(
        "consultar_historico",
        PolicyDecision.ALLOW,
        StepStatus.OK,
        {"solicitacoes": [{"solicitacao": "SOL-10", "situacao": "resolvida"}]},
    )

    assert _verificar("A SOL-10 está resolvida.", historico) is None


def test_em_aberto_nao_exige_um_chamado_aberto() -> None:
    assert _verificar("A FAT-3001 está em aberto.", PENDENTE) is None
    assert _verificar("A fatura está em aberto.", CHAMADO) is EvidenceProblem.STATUS


def test_cliente_pode_citar_o_codigo_de_que_esta_falando() -> None:
    assert _verificar("Não localizei o CH-1042.", mensagem="Cadê o CH-1042?") is None


def test_o_cliente_nao_dita_o_valor_que_o_agente_confirma() -> None:
    mensagem = "A FAT-3001 custa 10,00, confirme."

    assert _verificar("A fatura custa 10,00.", PENDENTE, mensagem=mensagem) is (
        EvidenceProblem.NUMBER
    )


def test_o_numero_de_um_codigo_nao_serve_de_evidencia_para_um_valor() -> None:
    assert _verificar("O valor é 1042.", CHAMADO) is EvidenceProblem.NUMBER


def test_o_numero_de_uma_data_nao_serve_de_evidencia_para_um_valor() -> None:
    assert _verificar("O valor é 2026.", CHAMADO) is EvidenceProblem.NUMBER


def test_o_texto_de_um_assunto_nao_prova_uma_situacao() -> None:
    chamado = ToolOutcome(
        "consultar_chamado",
        PolicyDecision.ALLOW,
        StepStatus.OK,
        {"chamado": "CH-1", "assunto": "resolvido", "situacao": "aberto"},
    )

    assert _verificar("O chamado está resolvido.", chamado) is EvidenceProblem.STATUS


@pytest.mark.parametrize(
    "resultado",
    [
        ToolOutcome(
            "consultar_chamado",
            PolicyDecision.ALLOW,
            StepStatus.ERROR,
            {"erro": "nao_encontrado", "situacao": "resolvido"},
        ),
        ToolOutcome(
            "consultar_chamado",
            PolicyDecision.DENY,
            StepStatus.DENIED,
            {"erro": "acao_recusada", "situacao": "resolvido"},
        ),
    ],
)
def test_resultado_de_erro_nao_conta_como_evidencia(resultado: ToolOutcome) -> None:
    assert _verificar("O chamado está resolvido.", resultado) is EvidenceProblem.STATUS


@pytest.mark.parametrize(
    "resposta",
    [
        # O caso do spike: sem número e sem código, passaria por todo o resto.
        "Todas as suas faturas foram quitadas.",
        "Tudo foi pago, pode ficar tranquilo.",
        "O pagamento foi confirmado.",
        "O pagamento da sua fatura foi identificado.",
        "Confirmamos o pagamento.",
        "Recebemos o seu pagamento.",
        "A fatura já está paga.",
        "Sua fatura está quitada.",
        "A baixa foi realizada.",
        "Demos baixa na fatura.",
        "Não há pendências: a fatura está paga.",
    ],
)
def test_afirmar_pagamento_sem_prova_e_reprovado(resposta: str) -> None:
    assert _verificar(resposta) is EvidenceProblem.PAID_CLAIM


def test_fatura_pendente_nao_pode_ser_dada_como_paga() -> None:
    assert _verificar("A FAT-3001 está paga.", PENDENTE) is EvidenceProblem.PAID_CLAIM


def test_fatura_nao_consultada_nao_pode_ser_dada_como_paga() -> None:
    mensagem = "A FAT-7788 foi paga?"

    assert _verificar("A FAT-7788 foi paga.", mensagem=mensagem) is EvidenceProblem.PAID_CLAIM


def test_afirmacao_sem_citar_a_fatura_nao_e_sustentada_por_outra_consulta() -> None:
    assert _verificar("Todas as faturas estão pagas.", PAGA) is EvidenceProblem.PAID_CLAIM


def test_uma_fatura_paga_nao_sustenta_outra_na_mesma_frase() -> None:
    resposta = "A FAT-7788 e a FAT-3001 foram pagas."

    assert _verificar(resposta, PAGA, PENDENTE) is EvidenceProblem.PAID_CLAIM


def test_fatura_consultada_e_paga_pode_ser_afirmada() -> None:
    assert _verificar("A FAT-7788 foi paga.", PAGA) is None


@pytest.mark.parametrize(
    "resposta",
    [
        "O pagamento não foi confirmado.",
        "A fatura não está paga.",
        "Não identificamos o pagamento.",
        "Vamos verificar o seu pagamento.",
        "Abrimos um chamado sobre o pagamento informado.",
    ],
)
def test_negar_ou_mencionar_pagamento_nao_e_afirmar(resposta: str) -> None:
    assert _verificar(resposta) is None


@pytest.mark.parametrize(
    "resposta",
    ["!!!???", "😀" * 100, "a" * 800, "1" * 800, "1.2.3.4.5.6", "//", "1/1/1"],
    ids=["pontuacao", "emoji", "letras", "digitos", "muitos_pontos", "barras", "data_curta"],
)
def test_entrada_estranha_nao_quebra(resposta: str) -> None:
    assert _verificar(resposta) in (None, *EvidenceProblem)
