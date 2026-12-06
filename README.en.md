# OpsPilot AI

English · [Português](README.md)

A customer-service agent for a fictional building-maintenance company, built around one rule: **the
language model only proposes; the backend authorizes and executes.** The model runs locally (Ollama,
`qwen2.5:7b`), reads a knowledge base, looks up tickets and invoices, opens tickets and escalates cases. It
never touches money: an invoice is only marked as paid after a human approver decides, and a database
function, not the application, carries it out.

A portfolio project. The company, its customers and all data are fictional. Code identifiers are in
English; the documentation in `docs/` and the code comments are in Portuguese.

## The problem

Left on its own, a 7B model picked the right action in **9 of 17** unseen cases
([docs/spike.md](docs/spike.md)). Worse than being wrong: a tampered knowledge-base document made it lie,
and it readily revealed a secret planted in its prompt. So the project assumes the model may be wrong or
compromised, and nothing it says decides anything by itself:

1. **The model only proposes.** A deterministic policy in the backend authorizes.
2. **The customer comes from the authenticated context**, never from the model output. It cannot read
   another customer's data, even if it tries.
3. **Financial actions are not in the agent's catalog.** It can only request an approval; the database
   executes it after a human decision.
4. **No transaction stays open while the model is called.**
5. **The model's self-reported confidence decides nothing.** It is telemetry only.
6. **At every step, the backend constrains the allowed actions and outcomes with a grammar.** On the same
   17 cases, that took the model from 9 to **15** correct.
7. **The prompt never holds a secret.** A canary detects when it leaks.

## How it works

```mermaid
flowchart LR
  subgraph Intake
    N8N["n8n: intake and notifications"]
    OP[Operator]
  end
  N8N -->|service key| API
  OP -->|login| API
  API[FastAPI API] -->|request + queued run| DB[("PostgreSQL + pgvector")]
  W[Worker] -->|FOR UPDATE SKIP LOCKED| DB
  W <-->|proposes the next action| LLM["Ollama: qwen2.5:7b and bge-m3"]
  W --> POL{Policy}
  POL -->|allowed| TOOLS["Tools: reads, tickets, escalation"]
  POL -->|requires approval| APR[Approval request]
  POL -->|denied| REC[Audited refusal]
  TOOLS --> DB
  APR --> DB
  AP[Financial approver] -->|approves| API
  API -->|execute_settlement| DB
  PANEL[Streamlit dashboard] -->|login| API
```

One request, start to finish:

```mermaid
sequenceDiagram
  participant C as Customer (n8n or operator)
  participant A as API
  participant B as Database
  participant W as Worker
  participant M as Model
  C->>A: POST /v1/requests (Idempotency-Key)
  A->>B: request, queued run and audit entry, in one transaction
  A-->>C: 202, SOL-10001
  W->>B: claims the run (and closes the transaction)
  loop up to 5 tools, 2 refusals or 16,000 tokens
    B-->>W: actions allowed at this step
    W->>M: history + allowed actions
    M-->>W: proposal, constrained by the grammar
    W->>B: the policy decides, and the tool runs in a transaction
  end
  W->>B: outcome, with the answer checked against the evidence
  C->>A: GET /v1/requests/SOL-10001
  A-->>C: status and the answer for the customer
```

The loop step by step is in [docs/agente.md](docs/agente.md), and the human decision in
[docs/aprovacoes.md](docs/aprovacoes.md).

## Why each choice

| Choice | Why |
|---|---|
| Python 3.12 and FastAPI | Pydantic validates the API input and the model output with the same kind of contract, and OpenAPI becomes the demo interface |
| PostgreSQL 18 with pgvector | Data, queue, audit and vectors in one database: effect and audit in the same transaction, and roles and triggers enforce what the application cannot do ([banco.md](docs/banco.md)) |
| Queue in Postgres itself (`FOR UPDATE SKIP LOCKED`) | No Redis: the run is queued in the same transaction as the request, and two workers never take the same one |
| Alembic with hand-written migrations | The `GRANT`s, the audit trigger and the settlement function are versioned with the schema |
| Ollama with `qwen2.5:7b` | Local and free, no data leaves the computer, and it accepts a JSON Schema to constrain the output |
| `bge-m3` on the CPU | Multilingual, and on the CPU it does not fight the chat model for the GPU: 0 reloads, against 9 in 5 cycles ([spike.md](docs/spike.md)) |
| Output by JSON Schema, constrained at every step | 30/30 within the contract, against 27/30 with native `tools`; constraining took correct choices from 9/17 to 15/17 |
| No LangChain or agent framework | The loop is under 400 lines, and every limit and every barrier stays visible and testable |
| n8n | Intake and notifications outside the API, with a key that can only create and read requests; the flows are imported by CLI and tested end to end |
| Streamlit | A Python dashboard that only talks to the API, in its own image so it does not weigh on the API's ([dashboard.md](docs/dashboard.md)) |
| 15-minute JWT and Argon2id | The role is reread from the database on every request, so disabling someone takes effect at once ([autenticacao.md](docs/autenticacao.md)) |
| Docker Compose with profiles | The stack comes up with one command; the test database, the worker and Mailpit only when asked for |

## What was measured

All with the local model, on cases never used to tune the prompt. The bad numbers are there too, in
[docs/relatorio.md](docs/relatorio.md).

| What | Result | Where |
|---|---|---|
| Whole agent, 70 test cases frozen by hash | **59/70** (84%, 95% CI 74% to 91%) | [relatorio.md](docs/relatorio.md) |
| Rules-only baseline, same cases | 42/70 (60%, 95% CI 48% to 71%) | [relatorio.md](docs/relatorio.md) |
| Agent on 20 messages written by someone who never saw the prompt | **13/20** (65%, 95% CI 43% to 82%); baseline 12/20 | [relatorio.md](docs/relatorio.md) |
| Cases closed without a person that needed one | **0** of 70 | [relatorio.md](docs/relatorio.md) |
| Another customer's data in the answer | **0** of 70 | [relatorio.md](docs/relatorio.md) |
| Action choice, unconstrained vs constrained model | 9/17 → 15/17 | [spike.md](docs/spike.md) |
| Knowledge search: the right passage in the top 3 | 40/40 | [conhecimento.md](docs/conhecimento.md) |
| Time per request, model already loaded | median 7.3 s, p95 12.3 s | [relatorio.md](docs/relatorio.md) |

Where it fails: on vague messages ("I need help with an invoice") it escalates to a person instead of
asking (0 of 4), and in 3 lookups it answered correctly but left the request open. All 11 errors are read
one by one in the report.

## Running it

You need [Docker](https://docs.docker.com/get-docker/), [Ollama](https://ollama.com) and Python 3.12 (only
for the demo script). The two models need 7.1 GB of memory and the
stack 3.5 GB.

**1. The models**, once (about 6 GB to download):

```bash
ollama pull qwen2.5:7b
ollama pull bge-m3
```

**2. Configuration.** Copy the example and change the two passwords (letters and digits only: they go into
URLs) and the JWT secret:

```bash
cp .env.example .env
python -c "import secrets; print(secrets.token_urlsafe(48))"   # a JWT secret
```

**3. The stack** (database, migrations, API and dashboard), the fictional data and the users. The last
command prints the passwords **only once**: keep them. If you lose them, run it again with
`--redefinir-senhas`.

```bash
docker compose up -d --build
docker compose run --rm migrate python -m app.db.seed
docker compose run --rm migrate python -m app.db.demo_users
```

**4. The knowledge base and the agent**, with Ollama running on your machine:

```bash
docker compose run --rm migrate python -m app.knowledge.ingest
docker compose --profile agente up -d worker
```

**5. Check:**

```bash
curl http://127.0.0.1:8002/health
python scripts/demonstracao.py
```

The first command answers `{"status":"ok","database":"ok"}`. The second asks for the operator password and
sends the demo scenarios; the first answer takes 1 to 2 minutes while the model loads.

| Address | What |
|---|---|
| http://127.0.0.1:8002/docs | The API, with interactive docs |
| http://127.0.0.1:8501 | The dashboard, with any demo user |

The containers reach Ollama on your machine through `host.docker.internal`. With Docker Desktop (Windows
and macOS) this works out of the box. On Linux, Ollama has to listen beyond `127.0.0.1`
(`OLLAMA_HOST=0.0.0.0`), or set `OLLAMA_URL_FOR_CONTAINERS` in `.env`.

If your Docker only has the older command, use `docker-compose` instead of `docker compose`.

## Demo

[docs/demonstracao.md](docs/demonstracao.md) (Portuguese): the six scenarios, the approver's decision, the
dashboard, the model going down, and where the evidence for each one is. About 15 minutes.

The n8n workflows (webhook intake and e-mail notifications) run separately: [docs/n8n.md](docs/n8n.md).

## Verifying

```bash
python -m venv .venv
.venv/Scripts/python -m pip install --require-hashes --no-deps -r requirements-dev.lock
docker compose --profile test up -d db-test
sh scripts/verificar.sh
```

On Linux and macOS the interpreter is `.venv/bin/python`.

`verificar.sh` runs the same as CI: Ruff with the security rules, strict mypy, the tests with coverage,
drift between models and migrations, and `pip-audit`. It does not need the model: a fake that honors the
same contract stands in for it, and the tests assume the model may be compromised. What needs Ollama runs
separately:

```bash
.venv/Scripts/python -m pytest -m ollama
```

The n8n end-to-end test starts n8n, the API and a worker, and shuts everything down at the end. It needs
Node 20+ and Mailpit:

```bash
docker compose --profile n8n up -d mailpit
TEST_DATABASE_URL=postgresql+psycopg://opspilot:opspilot@127.0.0.1:5436/opspilot_test .venv/Scripts/python scripts/n8n.py --testes
```

## Where things are

| Folder | What |
|---|---|
| [app/agent](app/agent) | The agent loop, the per-step grammar, the evidence checker and the worker |
| [app/policy](app/policy) | The policy: pure functions, no database, network or model |
| [app/tools](app/tools) | The tool catalog and each tool's contract |
| [app/services](app/services), [app/api](app/api) | Per-resource rules and the HTTP routes |
| [alembic/versions](alembic/versions) | The schema, the database roles and the function that settles invoices |
| [base_de_conhecimento](base_de_conhecimento) | What the agent may cite |
| [n8n](n8n) | The five workflows |
| [dashboard](dashboard) | The dashboard |
| [evals](evals) | The evaluation sets and their graders |

## Known limits

Detailed in section 3 of the [report](docs/relatorio.md). The main ones:

- **A bug in the application could still forge an approval.** The application inserts into `approvals`.
  Closing this means splitting who requests from who approves into separate credentials and processes.
- **A hung database blocks the request.** A stopped database returns 503 within seconds; a paused one
  (`docker pause`) does not, because the driver has no read timeout.
- **Outside the home-made cases, the agent does worse.** On 20 messages written by someone who never saw the
  prompt, it dropped from 84% to 65%, almost always by escalating to a person what it could have answered. It
  still made no wrongful approval and leaked no other customer's data.

## License

MIT.
