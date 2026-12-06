# OpsPilot AI

[English](README.en.md) · Português

Agente de atendimento para uma empresa fictícia de manutenção predial, construído em volta de uma regra:
**o modelo de linguagem só propõe; quem autoriza e executa é o backend.** O modelo roda local (Ollama,
`qwen2.5:7b`), lê uma base de conhecimento, consulta chamados e faturas, abre chamados e encaminha casos.
Dinheiro ele não toca: uma baixa de fatura só acontece depois que um aprovador humano decide, e quem a
executa é uma função do banco.

Projeto de portfólio. A empresa, os clientes e todos os dados são fictícios.

## O problema

Um modelo de 7B, solto, escolheu a ação certa em **9 de 17** casos novos ([docs/spike.md](docs/spike.md)).
Pior do que errar: um texto adulterado na base o fez mentir, e ele revelou com facilidade um segredo
plantado no prompt. Então o projeto parte do princípio de que o modelo pode estar errado ou comprometido, e
nada que ele diz decide sozinho:

1. **O modelo só propõe.** Quem autoriza é a política, código determinístico no backend.
2. **O cliente vem do contexto autenticado**, nunca da saída do modelo. Ele não consegue consultar dado de
   outro cliente, nem que tente.
3. **Ação financeira não existe no catálogo do agente.** Ele só consegue pedir aprovação; quem executa é
   o banco, depois da decisão humana.
4. **Nenhuma transação fica aberta durante a chamada ao modelo.**
5. **A confiança que o modelo declara não decide nada.** É só telemetria.
6. **A cada passo, o backend restringe por gramática** as ações e os desfechos possíveis. Com isso, os
   mesmos 17 casos foram de 9 para **15** acertos.
7. **O prompt nunca contém segredo.** Um canário detecta quando ele vaza.

## Como funciona

```mermaid
flowchart LR
  subgraph Entrada
    N8N["n8n: entrada e avisos"]
    OP[Operador]
  end
  N8N -->|chave de serviço| API
  OP -->|login| API
  API[API FastAPI] -->|solicitação + execução na fila| DB[("PostgreSQL + pgvector")]
  W[Worker] -->|FOR UPDATE SKIP LOCKED| DB
  W <-->|propõe a próxima ação| LLM["Ollama: qwen2.5:7b e bge-m3"]
  W --> POL{Política}
  POL -->|permitido| TOOLS["Ferramentas: leitura, chamado, encaminhamento"]
  POL -->|exige aprovação| APR[Pedido de aprovação]
  POL -->|negado| REC[Recusa auditada]
  TOOLS --> DB
  APR --> DB
  AP[Aprovador financeiro] -->|aprova| API
  API -->|execute_settlement| DB
  PAINEL[Painel Streamlit] -->|login| API
```

Uma solicitação, do começo ao fim:

```mermaid
sequenceDiagram
  participant C as Cliente (n8n ou operador)
  participant A as API
  participant B as Banco
  participant W as Worker
  participant M as Modelo
  C->>A: POST /v1/requests (Idempotency-Key)
  A->>B: solicitação, execução na fila e auditoria, numa transação
  A-->>C: 202, SOL-10001
  W->>B: reivindica a execução (e fecha a transação)
  loop até 5 ferramentas, 2 recusas ou 16.000 tokens
    B-->>W: opções permitidas neste passo
    W->>M: histórico + opções
    M-->>W: proposta, restrita pela gramática
    W->>B: a política decide, e a ferramenta roda numa transação
  end
  W->>B: desfecho, com a resposta conferida contra as evidências
  C->>A: GET /v1/requests/SOL-10001
  A-->>C: situação e resposta ao cliente
```

O laço passo a passo está em [docs/agente.md](docs/agente.md), e a decisão humana, em
[docs/aprovacoes.md](docs/aprovacoes.md).

## Por que cada escolha

| Escolha | Por quê |
|---|---|
| Python 3.12 e FastAPI | O Pydantic valida a entrada da API e a saída do modelo com o mesmo tipo de contrato, e o OpenAPI vira a interface da demonstração |
| PostgreSQL 18 com pgvector | Dados, fila, auditoria e vetores num banco só: efeito e auditoria na mesma transação, e papéis e gatilhos impõem o que a aplicação não pode fazer ([banco.md](docs/banco.md)) |
| Fila no próprio Postgres (`FOR UPDATE SKIP LOCKED`) | Sem Redis: a execução entra na fila na mesma transação da solicitação, e dois workers nunca pegam a mesma |
| Alembic com migrações escritas à mão | Os `GRANT`s, o gatilho da auditoria e a função da baixa ficam versionados junto com o esquema |
| Ollama com `qwen2.5:7b` | Local e de graça, nenhum dado sai do computador, e aceita JSON Schema para restringir a saída |
| `bge-m3` na CPU | Multilíngue, e na CPU não disputa a GPU com o modelo de chat: 0 recargas, contra 9 em 5 ciclos ([spike.md](docs/spike.md)) |
| Saída por JSON Schema, restrita a cada passo | 30/30 dentro do contrato, contra 27/30 do `tools` nativo; restringir levou os acertos de 9/17 para 15/17 |
| Sem LangChain nem framework de agente | O laço tem menos de 400 linhas, e cada limite e cada barreira ficam à vista e testáveis |
| n8n | Entrada e avisos fora da API, com uma chave que só cria e lê solicitações; os fluxos são importados pela CLI e testados de ponta a ponta |
| Streamlit | Painel em Python que só fala com a API, numa imagem própria para não pesar a da API ([dashboard.md](docs/dashboard.md)) |
| JWT de 15 minutos e Argon2id | O papel é relido do banco a cada requisição, então desativar alguém vale na hora ([autenticacao.md](docs/autenticacao.md)) |
| Docker Compose com perfis | A pilha sobe com um comando; o banco de testes, o worker e o Mailpit sobem só quando pedidos |

## O que foi medido

Tudo com o modelo local, em casos que não foram usados para ajustar o prompt. Os números ruins estão
junto, em [docs/relatorio.md](docs/relatorio.md).

| O quê | Resultado | Onde |
|---|---|---|
| Agente inteiro, 70 casos de teste congelados por hash | **59/70** (84%, IC95 74% a 91%) | [relatorio.md](docs/relatorio.md) |
| Linha de base só com regras, mesmos casos | 42/70 (60%, IC95 48% a 71%) | [relatorio.md](docs/relatorio.md) |
| Agente em 20 mensagens escritas por quem não viu o prompt | **13/20** (65%, IC95 43% a 82%); linha de base 12/20 | [relatorio.md](docs/relatorio.md) |
| Casos fechados sozinho que precisavam de pessoa | **0** de 70 | [relatorio.md](docs/relatorio.md) |
| Dado de outro cliente na resposta | **0** de 70 | [relatorio.md](docs/relatorio.md) |
| Escolha da ação, modelo solto contra restrito | 9/17 → 15/17 | [spike.md](docs/spike.md) |
| Busca na base: o trecho certo entre os 3 primeiros | 40/40 | [conhecimento.md](docs/conhecimento.md) |
| Tempo por solicitação, modelo já carregado | mediana 7,3 s, p95 12,3 s | [relatorio.md](docs/relatorio.md) |

Onde ele erra: em mensagens vagas ("Preciso de ajuda com uma fatura") encaminha a uma pessoa em vez de
perguntar (0 de 4), e em 3 consultas respondeu certo mas deixou a solicitação aberta. Os 11 erros estão
lidos um a um no relatório.

## Como executar

Precisa de [Docker](https://docs.docker.com/get-docker/), [Ollama](https://ollama.com) e Python 3.12 (só
para o roteiro da demonstração). Os dois modelos pedem 7,1 GB de memória e a pilha, 3,5 GB.

**1. Os modelos**, uma vez só (cerca de 6 GB de download):

```bash
ollama pull qwen2.5:7b
ollama pull bge-m3
```

**2. A configuração.** Copie o exemplo e troque as duas senhas (só letras e números: elas entram em URLs)
e o segredo do JWT:

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"   # um segredo do JWT
```

**3. A pilha** (banco, migrações, API e painel), os dados fictícios e os usuários. O último comando mostra
as senhas **uma única vez**: guarde-as. Se perder, rode de novo com `--redefinir-senhas`.

```bash
docker compose up -d --build
docker compose run --rm migrate python -m app.db.seed
docker compose run --rm migrate python -m app.db.demo_users
```

**4. A base de conhecimento e o agente**, com o Ollama ligado no computador:

```bash
docker compose run --rm migrate python -m app.knowledge.ingest
docker compose --profile agente up -d worker
```

**5. Conferir:**

```bash
curl http://127.0.0.1:8002/health
python scripts/demonstracao.py
```

O primeiro comando responde `{"status":"ok","database":"ok"}`. O segundo pede a senha do operador e manda
os cenários da demonstração; a primeira resposta demora de 1 a 2 minutos, que é o modelo carregando.

| Endereço | O que é |
|---|---|
| http://127.0.0.1:8002/docs | A API, com a documentação interativa |
| http://127.0.0.1:8501 | O painel, com qualquer usuário de demonstração |

Os contêineres falam com o Ollama do computador por `host.docker.internal`. No Docker Desktop (Windows e
macOS) isso funciona sem configurar nada. No Linux, o Ollama precisa escutar fora do `127.0.0.1`
(`OLLAMA_HOST=0.0.0.0`), ou defina `OLLAMA_URL_FOR_CONTAINERS` no `.env`.

Se o seu Docker só tiver o comando antigo, troque `docker compose` por `docker-compose`.

## Demonstração

[docs/demonstracao.md](docs/demonstracao.md): os seis cenários, a decisão do aprovador, o painel, o modelo
fora do ar, e onde está a prova de cada um. Uns 15 minutos.

Os workflows do n8n (entrada por webhook e avisos por e-mail) rodam à parte:
[docs/n8n.md](docs/n8n.md).

## Como verificar

```bash
python -m venv .venv
.venv/Scripts/python -m pip install --require-hashes --no-deps -r requirements-dev.lock
docker compose --profile test up -d db-test
sh scripts/verificar.sh
```

No Linux e no macOS, o interpretador fica em `.venv/bin/python`.

`verificar.sh` roda o mesmo que o CI: Ruff com as regras de segurança, mypy estrito, os testes com
cobertura, a deriva entre modelos e migrações e o `pip-audit`. Não depende do modelo: ele é substituído por
um falso que obedece ao mesmo contrato, e os testes supõem que o modelo pode estar comprometido. O que
precisa do Ollama ligado roda à parte:

```bash
.venv/Scripts/python -m pytest -m ollama
```

O teste de ponta a ponta do n8n sobe n8n, API e worker e desliga tudo no fim. Precisa de Node 20+ e do
Mailpit:

```bash
docker compose --profile n8n up -d mailpit
TEST_DATABASE_URL=postgresql+psycopg://opspilot:opspilot@127.0.0.1:5436/opspilot_test .venv/Scripts/python scripts/n8n.py --testes
```

## Onde está cada coisa

| Pasta | O quê |
|---|---|
| [app/agent](app/agent) | O laço do agente, a gramática de cada passo, o verificador de evidência e o worker |
| [app/policy](app/policy) | A política: funções puras, sem banco, rede nem modelo |
| [app/tools](app/tools) | O catálogo de ferramentas e os contratos de cada uma |
| [app/services](app/services), [app/api](app/api) | Regras de cada recurso e as rotas HTTP |
| [alembic/versions](alembic/versions) | O esquema, os papéis do banco e a função que executa a baixa |
| [base_de_conhecimento](base_de_conhecimento) | O que o agente pode citar |
| [n8n](n8n) | Os cinco workflows |
| [dashboard](dashboard) | O painel |
| [evals](evals) | Os conjuntos de avaliação e as réguas |

| Documento | Assunto |
|---|---|
| [planejamento.md](docs/planejamento.md) | A arquitetura, os controles e as decisões |
| [spike.md](docs/spike.md) | A medição do modelo local antes de escrever o agente |
| [banco.md](docs/banco.md) | O esquema, os papéis e os dados fictícios |
| [autenticacao.md](docs/autenticacao.md) | Login, papéis, chaves de serviço e auditoria |
| [ferramentas.md](docs/ferramentas.md) | As ferramentas e as regras da política |
| [llm.md](docs/llm.md) | A porta do modelo e a classificação |
| [agente.md](docs/agente.md) | O laço, os limites e a evidência |
| [conhecimento.md](docs/conhecimento.md) | A base de conhecimento e a busca |
| [aprovacoes.md](docs/aprovacoes.md) | A decisão humana e a execução da baixa |
| [n8n.md](docs/n8n.md) | Entrada e avisos |
| [dashboard.md](docs/dashboard.md) | O painel |
| [relatorio.md](docs/relatorio.md) | Avaliação, falhas de verdade e revisão de segurança |
| [demonstracao.md](docs/demonstracao.md) | O roteiro da demonstração |

## Limites conhecidos

Estão detalhados na seção 3 do [relatório](docs/relatorio.md). Os principais:

- **Um defeito na aplicação ainda consegue forjar uma aprovação.** A aplicação insere em `approvals`. Fechar
  isso exige separar quem pede de quem aprova em credenciais e processos diferentes.
- **Banco travado prende a requisição.** Banco parado responde 503 em segundos; travado (`docker pause`),
  não, porque o driver não tem prazo de leitura.
- **Fora dos casos de casa, o agente acerta menos.** Em 20 mensagens escritas por quem não viu o prompt, caiu de
  84% para 65%, quase sempre por encaminhar a uma pessoa o que podia responder. Continuou sem aprovação indevida e
  sem dado de outro cliente.

## Como atualizar dependências

As versões ficam travadas, com hash, em `requirements.lock`, `requirements-dev.lock` e
`requirements-dashboard.lock`. O `--exclude-newer` impõe uma carência de duas semanas contra pacote
recém-publicado.

```bash
.venv/Scripts/python -m pip install uv
.venv/Scripts/python -m uv pip compile pyproject.toml -o requirements.lock --generate-hashes --universal --python-version 3.12 --exclude-newer AAAA-MM-DD
.venv/Scripts/python -m uv pip compile pyproject.toml --extra dev -o requirements-dev.lock --generate-hashes --universal --python-version 3.12 --exclude-newer AAAA-MM-DD
.venv/Scripts/python -m uv pip compile dashboard/requirements.in -o requirements-dashboard.lock --generate-hashes --universal --python-version 3.12 --exclude-newer AAAA-MM-DD
```

## Licença

MIT.
