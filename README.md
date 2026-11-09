# OpsPilot AI

Agente de operações empresariais com autorização determinística e supervisão humana.
O modelo de linguagem só **propõe** ações; quem autoriza e executa é o backend.
Projeto de portfólio, com empresa e dados inteiramente fictícios.

> **Em construção.** Estão prontos a base do repositório, a medição do modelo local, o banco de
> dados, a autenticação, as ferramentas, o motor de política, a porta do modelo, a classificação,
> o laço do agente, a base de conhecimento e a decisão humana sobre as aprovações. A rota de entrada ainda
> não existe. O plano
> está em [docs/planejamento.md](docs/planejamento.md), a medição em [docs/spike.md](docs/spike.md), o
> banco em [docs/banco.md](docs/banco.md), a autenticação em
> [docs/autenticacao.md](docs/autenticacao.md), as ferramentas em
> [docs/ferramentas.md](docs/ferramentas.md), a classificação em [docs/llm.md](docs/llm.md), o laço em
> [docs/agente.md](docs/agente.md), a base em [docs/conhecimento.md](docs/conhecimento.md) e as aprovações em
> [docs/aprovacoes.md](docs/aprovacoes.md). Este README ganha a versão completa na etapa 13.

## Como executar

Requer Python 3.12 e Docker. Nos comandos, `docker-compose` e `docker compose` são
equivalentes; use o que funcionar na sua instalação.

```bash
cp .env.example .env    # e troque as duas senhas, usando só letras e números, e o segredo do JWT
docker-compose up -d --build
docker-compose run --rm migrate python -m app.db.seed
docker-compose run --rm migrate python -m app.db.demo_users   # mostra as senhas uma única vez
curl http://127.0.0.1:8002/health
```

As senhas geradas não ficam guardadas. Se perdê-las, rode de novo com `--redefinir-senhas`.

## Como verificar

```bash
python -m venv .venv
.venv/Scripts/python -m pip install --require-hashes --no-deps -r requirements-dev.lock
docker-compose --profile test up -d db-test
sh scripts/verificar.sh
```

No Linux e no macOS, o interpretador fica em `.venv/bin/python`.

Isso não depende do modelo. O que precisa do Ollama ligado é separado, e falha se ele não estiver:

```bash
.venv/Scripts/python -m pytest -m ollama
```

## Como atualizar dependências

As versões ficam travadas, com hash, em `requirements.lock` e `requirements-dev.lock`.
O `--exclude-newer` impõe uma carência de duas semanas contra pacote recém-publicado.

```bash
.venv/Scripts/python -m pip install uv
.venv/Scripts/python -m uv pip compile pyproject.toml -o requirements.lock --generate-hashes --universal --python-version 3.12 --exclude-newer AAAA-MM-DD
.venv/Scripts/python -m uv pip compile pyproject.toml --extra dev -o requirements-dev.lock --generate-hashes --universal --python-version 3.12 --exclude-newer AAAA-MM-DD
```

## Licença

MIT.
