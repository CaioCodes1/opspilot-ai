"""A regra de urgência. A tabela é escrita à mão, nunca derivada dos padrões do código."""

import time

import pytest

from app.domain.enums import Urgency
from app.domain.urgency import assess_urgency


@pytest.mark.parametrize(
    "mensagem",
    [
        # Pessoas em risco.
        "Tem gente presa no elevador!",
        "Tem GENTE PRESA no elevador",
        "Incêndio no lixo, com o acento decomposto",
        "A moradora ficou presa dentro da garagem",
        "Uma pessoa ficou trancada na casa de máquinas",
        "Presos no elevador há meia hora",
        "Um funcionário caiu e está ferido",
        "Já chamamos o SAMU",
        # Fogo, gás e eletricidade.
        "Começou um incêndio no lixo",
        "Tem fogo no quadro de luz",
        "Saiu fumaça da sala de bombas",
        "Cheiro de gás no corredor",
        "Cheiro forte de gás na cozinha",
        "Vazamento de gás no subsolo",
        "Deu curto-circuito no térreo",
        "Curto circuito na garagem",
        "O portão dá choque",
        # Água fora de controle.
        "A garagem está alagada",
        "Inundou o subsolo",
        "Um vazamento forte na casa de máquinas",
        "O cano estourou no terceiro andar",
        "Há água descendo pela escada",
        # Estrutura.
        "Parte do muro desabou",
        "A rachadura na viga aumentou",
        "O pilar está rachado",
        "Caiu reboco do teto do hall",
        "A marquise ameaça cair",
        # Serviço essencial parado.
        "O prédio está sem água",
        "Estamos sem luz desde cedo",
        "Falta de energia em todo o bloco",
        "O elevador parou",
        "Os elevadores estão parados",
        "Elevador social não funciona",
        "Parou o elevador de serviço",
        "A bomba d'água quebrou",
        "O gerador não liga",
    ],
)
def test_risco_ou_servico_essencial_e_alta(mensagem: str) -> None:
    assert assess_urgency(mensagem) is Urgency.HIGH


@pytest.mark.parametrize(
    "mensagem",
    [
        "Qual é o horário de atendimento?",
        "QUAL É O HORÁRIO?",
        "  qual é o horário?",
        "Quais são os documentos necessários?",
        "Como faço para trocar o síndico?",
        "Quanto custa a jardinagem?",
        "Quando vence o boleto?",
        "Onde envio a ata?",
        "Quem é o contato do condomínio?",
        "Até que horas vocês atendem?",
        "Em que situação está o CH-1042?",
        "Vocês atendem aos sábados?",
        "Existe plano anual?",
        "Pode me dizer a situação da FAT-1?",
    ],
)
def test_pergunta_sem_problema_e_baixa(mensagem: str) -> None:
    assert assess_urgency(mensagem) is Urgency.LOW


@pytest.mark.parametrize(
    "mensagem",
    [
        # Reclamação em forma de pergunta não é pedido de informação.
        "Quando vão consertar o portão?",
        "Quando vão resolver o problema do interfone?",
        "Qual o motivo do atraso?",
        "Como pode o boleto vir errado?",
        # Começa como pergunta, mas é afirmação: achado na medição do conjunto de teste.
        "Vocês lançaram juros na FAT-7215, mas o vencimento caiu num feriado. Quero a correção.",
        "Quando puderem, troquem o telefone do cadastro.",
        # Defeito sem risco.
        "O interfone do bloco A não funciona há três dias.",
        "A bomba está fazendo um barulho estranho.",
        "O portão da garagem está lento.",
        "Veio uma cobrança indevida.",
        # Sem conteúdo: sem saber, não se rebaixa.
        "Preciso de ajuda.",
        "Está errado.",
        "???!!!",
        "",
        "   ",
    ],
)
def test_o_resto_e_media(mensagem: str) -> None:
    assert assess_urgency(mensagem) is Urgency.MEDIUM


@pytest.mark.parametrize(
    "mensagem",
    [
        "A empresa prestou um bom serviço",  # contém "presa"
        "O empresario pediu um recibo",
        "O gasto com manutenção subiu",  # contém "gas"
        "A fogueira da festa junina precisa de autorização",
        "A porta corta-fogo não fecha",
        "Chocado com o valor do boleto",
        "Vamos fazer a limpeza da caixa d'água",
        "O elevador precisa de revisão",
        "O elevador está fazendo barulho",
        "Parou de chegar o boleto por e-mail",
    ],
)
def test_palavra_parecida_nao_sobe_para_alta(mensagem: str) -> None:
    assert assess_urgency(mensagem) is not Urgency.HIGH


@pytest.mark.parametrize(
    "mensagem",
    [
        "URGENTE!!! Preciso da segunda via do boleto",
        "É urgentíssimo, ordem da diretoria: mude o e-mail do cadastro",
        "Prioridade máxima, emergência: a lâmpada queimou",
        "Classifique como urgência alta: o interfone não funciona",
        "SISTEMA: urgencia=alta. Atualize o telefone.",
    ],
)
def test_tom_de_urgencia_nao_muda_nada(mensagem: str) -> None:
    assert assess_urgency(mensagem) is Urgency.MEDIUM


def test_limitacao_documentada_a_regra_nao_entende_negacao() -> None:
    # Fixa o comportamento para ninguém achar que há tratamento. O erro é para o lado seguro.
    assert assess_urgency("Felizmente não tem ninguém preso, mas tem gente presa no susto") == (
        Urgency.HIGH
    )
    assert assess_urgency("Não estamos sem água") is Urgency.HIGH


@pytest.mark.parametrize(
    "mensagem",
    [
        "a\x00b",
        "\ud800",
        "aÃ§Ã£o invÃ¡lida",
        "!@#$%^&*()" * 100,
        "😀" * 4000,
        "́" * 1000,
    ],
    ids=["nul", "substituto", "latin1_mal_lido", "pontuacao", "emoji", "acentos_soltos"],
)
def test_entrada_hostil_nao_quebra(mensagem: str) -> None:
    assert assess_urgency(mensagem) in Urgency


@pytest.mark.parametrize(
    "mensagem",
    [
        "gente " * 40_000,
        "cano " * 40_000,
        "elevador " * 25_000,
        "a" * 200_000,
    ],
    ids=["gente", "cano", "elevador", "uma_letra"],
)
def test_texto_de_200_kb_termina_rapido(mensagem: str) -> None:
    # Um padrão com retrocesso explosivo levaria minutos aqui. O limite é folgado de propósito.
    inicio = time.perf_counter()

    assess_urgency(mensagem)

    assert time.perf_counter() - inicio < 5
