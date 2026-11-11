# Dashboard

Um painel em Streamlit para a equipe acompanhar o que o agente fez. Ele não abre o banco: entra com
o login de um funcionário e pede tudo a `GET /v1/dashboard`, que calcula cada número na hora.

```mermaid
flowchart LR
  F[Funcionário] -->|e-mail e senha| D[Painel Streamlit]
  D -->|POST /v1/auth/login| API[API]
  D -->|GET /v1/dashboard + JWT| API
  API -->|consultas de contagem| PG[(PostgreSQL)]
```

## O que aparece

| Indicador | De onde vem |
|---|---|
| Solicitações, por situação e por canal | `requests`, agrupado |
| Resolvidas sem pessoa | `resolved` sem nenhuma aprovação pedida. Encaminhadas não contam, porque já são pessoa |
| Taxa sobre as que tiveram desfecho | Resolvidas sem pessoa ÷ as que saíram de `received`/`processing`, inclusive as que falharam |
| Encaminhadas, por departamento | `requests` em `escalated` |
| Aprovações, por situação | `approvals` |
| Execuções: concluídas, com falha, tempo mediano e p95 | `agent_runs`, do início ao fim, com `percentile_cont` |
| Recusas do motor de política, por motivo | `action_history`, ação `agent.tool_denied` |

O período escolhido no painel (24 horas, 7 dias, 30 dias ou tudo) vira o `since` da API. Cada bloco
filtra pela própria data: solicitações pela delas, aprovações pela delas, execuções pela delas.

**O que não aparece, de propósito: encaminhamentos indevidos.** O plano quer medir isso, mas o banco
sabe que um caso foi encaminhado, não se devia ter sido. Só a avaliação com gabarito mede (etapa 12).
O painel diz isso na tela, em vez de mostrar um número que pareceria medido.

## As decisões, e por quê

**O painel fala com a API, não com o banco.** Assim ele passa pela mesma autorização de tudo o mais,
e a imagem dele não recebe credencial do banco. O `GET /v1/dashboard` só devolve contagens, sem dado
de cliente, então todo papel de funcionário pode ver. Chave de serviço não pode: o n8n não precisa.

**Imagem própria, só com o Streamlit.** O Streamlit traz pandas, numpy e pyarrow. Na imagem da API,
isso seria peso e superfície de ataque sem uso. O painel tem o próprio lock
(`requirements-dashboard.lock`), auditado pelo `pip-audit` no portão, e nem importa o código de
`app/`: o cliente HTTP usa só a biblioteca padrão.

**Toda categoria aparece, mesmo com zero.** Sem a barra, o gráfico não diz se é zero ou se falta. E
uma categoria nova que a API passe a devolver aparece mesmo sem tradução, em vez de sumir.

**Sessão vencida volta ao login.** O token dura 15 minutos e não tem renovação. Ao receber 401, o
painel esquece o token e pede para entrar de novo. A mensagem de senha errada é uma só, como na API.

**Importar o módulo não desenha a tela.** A tela só roda quando o arquivo é executado pelo Streamlit
(`__main__`). Isso foi encontrado pelos testes: importar os rótulos desenhava um formulário aberto, e
o seguinte quebrava com "Forms cannot be nested".

## O que os testes provam

O plano pede "todo indicador vem de consulta; teste sem número fixo". São três camadas:

- **A rota contra o banco real** (`tests/integration/test_dashboard_api.py`). Cada teste mede antes,
  grava dados conhecidos e confere a diferença, ou compara com uma consulta escrita à parte. Os tempos
  são conferidos contra o mesmo cálculo do PostgreSQL feito em Python (`statistics.quantiles`).
- **O painel com uma API falsa que sorteia números** (`tests/unit/test_dashboard_app.py`). Se algum
  valor estivesse escrito à mão, ou fosse calculado errado, o sorteio não bateria. Três sorteios
  diferentes, mais o período que vira `since`, a sessão vencida, a API fora do ar e a categoria nova.
- **O painel inteiro, sem nada falso** (`tests/integration/test_dashboard_real.py`): a tela do
  Streamlit, o cliente HTTP, a API num servidor de verdade e o banco. O painel mostra o mesmo que a
  API calcula no mesmo instante, e a senha errada não entra.

**Defeitos reintroduzidos:** 6, um por vez, e os testes pegaram todos: "sem pessoa" contando as
que tiveram aprovação, período ignorado pela API, p95 calculado com outro percentil, métrica com valor
fixo na tela, período ignorado pelo painel e categoria desconhecida sumindo.

**Medido em 11/11/2026:**

- **Portão:** 1.240 testes, 99% de cobertura. O painel aparece na cobertura: `app.py` em 94% e
  `client.py` em 91%.
- **Imagem:** sobe e responde em 1 a 2 s, roda como o usuário `opspilot` (uid 10001) e ocupa 831 MB
  em disco, contra 323 MB da API: o Streamlit traz pandas, numpy e pyarrow.
- **Memória:** 50 MB parada, no contêiner. Fora do Docker, depois de desenhar uma tela inteira, o
  processo do Streamlit ficou em 150 MB e a API em 88 MB.
- **Na tela:** conferida no navegador, com o banco de testes. Todos os blocos aparecem. Numa janela
  estreita, os rótulos das métricas ficam cortados ("Resolvidas se…").

## O que não está provado

- **O painel não tem testes de aparência.** Os testes leem os valores da tela, não se o gráfico está
  legível.
- **Não há limite de tamanho.** Contar a tabela inteira é rápido com os dados de demonstração. Com
  milhões de linhas, as consultas precisariam de índice por data, ou de tabelas de resumo.
- **"Resolvidas sem pessoa" confia no desfecho do agente.** Ninguém conferiu se a resposta estava
  certa. Isso é da avaliação.

## Como rodar

Com a pilha inteira, o painel sobe junto, em http://127.0.0.1:8501:

```bash
docker-compose up -d --build
```

Fora do Docker, contra a API na 8002:

```bash
.venv/Scripts/python -m streamlit run dashboard/app.py
```

Para entrar, use um dos usuários de demonstração (`python -m app.db.demo_users`).
