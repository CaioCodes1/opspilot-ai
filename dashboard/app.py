"""Painel do OpsPilot.

    streamlit run dashboard/app.py

Todo número vem de `GET /v1/dashboard`, calculado pela API na hora. Aqui só se desenha, com duas
contas sobre esses números (o total e a taxa) e nenhum valor escrito à mão. Os nomes das categorias
são traduzidos, mas uma categoria nova que a API passe a devolver aparece mesmo sem tradução, em vez
de sumir.
"""

import sys
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import streamlit as st

# O `streamlit run` põe no caminho só a pasta do script; o pacote `dashboard` está um nível acima.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dashboard import client

STATUS = {
    "received": "Recebida",
    "processing": "Em tratamento",
    "resolved": "Resolvida",
    "awaiting_info": "Aguardando informação",
    "escalated": "Encaminhada",
    "awaiting_approval": "Aguardando aprovação",
    "blocked": "Recusada",
    "failed": "Falhou",
}
CHANNEL = {"api": "API", "n8n": "n8n", "dashboard": "Painel"}
DEPARTMENT = {
    "financial": "Financeiro",
    "technical": "Técnico",
    "registration": "Cadastro",
    "administrative": "Administrativo",
}
APPROVAL = {
    "pending": "Pendente",
    "approved": "Aprovada",
    "rejected": "Recusada",
    "expired": "Vencida",
    "executed": "Executada",
}
PERIODS: dict[str, timedelta | None] = {
    "Últimas 24 horas": timedelta(days=1),
    "Últimos 7 dias": timedelta(days=7),
    "Últimos 30 dias": timedelta(days=30),
    "Tudo": None,
}


def _rows(values: Mapping[str, int], labels: Mapping[str, str]) -> list[dict[str, Any]]:
    return [
        {"categoria": labels.get(key, key), "quantidade": count} for key, count in values.items()
    ]


def _block(title: str, values: Mapping[str, int], labels: Mapping[str, str]) -> None:
    st.subheader(title)
    if not values:
        st.caption("Nada no período.")
        return
    rows = _rows(values, labels)
    st.bar_chart(rows, x="categoria", y="quantidade", horizontal=True)
    st.dataframe(rows, hide_index=True)


def _seconds(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f} s"


def _login() -> None:
    st.title("OpsPilot")
    aviso = st.session_state.pop("aviso", None)
    if aviso:
        st.warning(aviso)
    with st.form("entrar"):
        email = st.text_input("E-mail")
        password = st.text_input("Senha", type="password")
        if st.form_submit_button("Entrar"):
            try:
                st.session_state.token = client.login(email, password)
            except client.ApiError as error:
                # Mesma mensagem para e-mail errado e senha errada, como a própria API.
                st.error("E-mail ou senha incorretos." if error.status == 401 else error.message)
                return
            st.rerun()


def _panel(token: str) -> None:
    period = st.sidebar.selectbox("Período", list(PERIODS))
    if st.sidebar.button("Sair"):
        del st.session_state.token
        st.rerun()
    window = PERIODS[period]
    since = None if window is None else datetime.now(UTC) - window
    try:
        data = client.dashboard(token, since)
    except client.ApiError as error:
        if error.status == 401:
            # O token dura minutos e não pode ser renovado: entrar de novo é o caminho.
            del st.session_state.token
            st.session_state.aviso = "Sua sessão expirou. Entre de novo."
            st.rerun()
        st.error("Sem permissão para ver o painel." if error.status == 403 else error.message)
        return

    st.title("OpsPilot")
    by_status: dict[str, int] = data["requests_by_status"]
    finished = data["finished"]
    without_human = data["resolved_without_human"]
    columns = st.columns(4)
    columns[0].metric("Solicitações", sum(by_status.values()))
    columns[1].metric(
        "Resolvidas sem pessoa",
        without_human,
        help="Resolvidas pelo agente, sem nenhuma aprovação pedida. Encaminhadas não contam.",
    )
    columns[2].metric(
        "Das que tiveram desfecho",
        f"{without_human / finished:.0%}" if finished else "—",
        help="Resolvidas sem pessoa sobre todas as que já tiveram desfecho, inclusive as falhas.",
    )
    columns[3].metric("Falharam", by_status.get("failed", 0))

    _block("Situação das solicitações", by_status, STATUS)
    _block("Por onde chegaram", data["requests_by_channel"], CHANNEL)
    _block("Encaminhadas, por departamento", data["escalated_by_department"], DEPARTMENT)
    _block("Aprovações", data["approvals_by_status"], APPROVAL)

    st.subheader("Execuções do agente")
    runs = data["runs"]
    run_columns = st.columns(4)
    run_columns[0].metric("Concluídas", runs["completed"])
    run_columns[1].metric("Com falha", runs["failed"])
    run_columns[2].metric("Tempo mediano", _seconds(runs["duration_p50_s"]))
    run_columns[3].metric("Tempo p95", _seconds(runs["duration_p95_s"]))

    _block("Recusas do motor de política, por motivo", data["policy_denials"], {})

    st.info(
        "Encaminhamentos indevidos não aparecem aqui: o banco sabe que um caso foi encaminhado, "
        "não se devia ter sido. Isso é medido na avaliação, com gabarito."
    )
    st.caption(f"Calculado pela API em {data['generated_at']}.")


def main() -> None:
    st.set_page_config(page_title="OpsPilot", layout="wide")
    token = st.session_state.get("token")
    if token is None:
        _login()
    else:
        _panel(token)


# O `streamlit run` executa o arquivo como `__main__`. Importar o módulo (para ler os rótulos, por
# exemplo) não desenha nada.
if __name__ == "__main__":
    main()
