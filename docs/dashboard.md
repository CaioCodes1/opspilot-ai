# Dashboard

## O que resolve

A equipe precisa acompanhar o que o agente fez: quanto resolveu sozinho, quanto encaminhou, quanto falhou e o que o
motor de política recusou. O painel mostra isso calculado na hora, sem número guardado.

## Como funciona

```mermaid
flowchart LR
  F[Funcionário] -->|e-mail e senha| D[Painel Streamlit]
  D -->|POST /v1/auth/login| API[API]
  D -->|GET /v1/dashboard + JWT| API
  API -->|consultas de contagem| PG[(PostgreSQL)]
```

| Indicador | De onde vem |
|---|---|
| Solicitações, por situação e por canal | `requests`, agrupado |
| Resolvidas sem pessoa | `resolved` sem nenhuma aprovação pedida. Encaminhadas não contam |
| Taxa sobre as que tiveram desfecho | Resolvidas sem pessoa ÷ as que saíram de `received`/`processing`, inclusive as que falharam |
| Encaminhadas, por departamento | `requests` em `escalated` |
| Aprovações, por situação | `approvals` |
| Execuções: concluídas, com falha, tempo mediano e p95 | `agent_runs`, do início ao fim, com `percentile_cont` |
| Recusas do motor de política, por motivo | `action_history`, ação `agent.tool_denied` |

O período escolhido (24 horas, 7 dias, 30 dias ou tudo) vira o `since` da API. Cada bloco filtra pela própria data.

## Como usar

Com a pilha inteira, o painel sobe junto, em http://127.0.0.1:8501:

```bash
docker compose up -d --build
```

Fora do Docker, contra a API na 8002:

```bash
.venv/Scripts/python -m streamlit run dashboard/app.py
```

Para entrar, use um dos usuários de demonstração (`python -m app.db.demo_users`).

## Por que assim

- **O painel fala com a API, não com o banco.** Passa pela mesma autorização de tudo o mais, e a imagem dele não
  recebe credencial do banco. `GET /v1/dashboard` só devolve contagens, sem dado de cliente, então todo papel de
  funcionário pode ver. Chave de serviço não: o n8n não precisa.
- **Imagem própria, só com o Streamlit.** Ele traz pandas, numpy e pyarrow: a imagem do painel ocupa 831 MB, contra
  323 MB da API. Na imagem da API isso seria peso e superfície de ataque sem uso. O painel tem o próprio lock
  (`requirements-dashboard.lock`), auditado pelo `pip-audit`, e não importa `app/`: o cliente HTTP usa só a biblioteca
  padrão.
- **Encaminhamento indevido não aparece, de propósito.** O banco sabe que um caso foi encaminhado, não se devia ter sido.
  Só a avaliação com gabarito mede isso ([docs/relatorio.md](relatorio.md)). O painel diz isso na tela, em vez de
  mostrar um número que pareceria medido.
- **Toda categoria aparece, mesmo com zero.** Sem a barra, o gráfico não diz se é zero ou se falta. Uma categoria nova
  da API aparece mesmo sem tradução.
- **Sessão vencida volta ao login.** O token dura 15 minutos e não tem renovação. A mensagem de senha errada é uma só,
  como na API.
- **Importar o módulo não desenha a tela.** A tela só roda pelo Streamlit (`__main__`); senão, importar os rótulos
  abriria um formulário e o seguinte quebraria com "Forms cannot be nested".

## O que os testes provam

Nenhum indicador tem número fixo nos testes:

- **A rota contra o banco real** (`tests/integration/test_dashboard_api.py`): cada teste mede antes, grava dados
  conhecidos e confere a diferença, ou compara com uma consulta escrita à parte. Os tempos são conferidos contra o
  mesmo cálculo em Python (`statistics.quantiles`).
- **O painel com uma API falsa que sorteia números** (`tests/unit/test_dashboard_app.py`): valor escrito à mão ou
  calculado errado não bateria com o sorteio.
- **O painel inteiro, sem nada falso** (`tests/integration/test_dashboard_real.py`): a tela, o cliente HTTP, a API num
  servidor de verdade e o banco mostram o mesmo número no mesmo instante.

## Limites

- **Sem testes de aparência.** Os testes leem os valores da tela, não se o gráfico está legível. Numa janela estreita,
  os rótulos das métricas ficam cortados.
- **Sem limite de tamanho.** Com milhões de linhas, as consultas precisariam de índice por data ou de tabelas de resumo.
- **"Resolvidas sem pessoa" confia no desfecho do agente.** Se a resposta estava certa, só a avaliação diz.
