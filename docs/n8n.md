# Workflows do n8n

## O que resolve

A mensagem do condomínio precisa entrar, a situação precisa ser consultável de fora, e cliente, financeiro e suporte
precisam ser avisados quando algo muda. O n8n é essa ponta de fora. Ele não decide nada: fala com a API por uma chave
de serviço com dois escopos, `requests:create` e `requests:read`, então não lê aprovações, não aprova, não lê a
auditoria e não cria outras chaves.

## Como funciona

```mermaid
flowchart LR
  C[Condomínio] -->|POST webhook| F1[1 Entrada]
  C -->|GET webhook| F2[2 Consulta]
  F1 -->|POST /v1/requests| API[API]
  F2 -->|GET /v1/requests/SOL| API
  API --> PG[(PostgreSQL)]
  WK[Worker do agente] --> PG
  T[A cada minuto] --> F3[3 Aviso de desfecho] & F4[4 Aviso de aprovação] & F5[5 Alerta de falha]
  F3 & F4 & F5 -->|GET /v1/requests?status=...| API
  F3 -->|cliente| M[Mailpit]
  F4 -->|financeiro| M
  F5 -->|suporte| M
```

| Arquivo | O que faz | Chama |
|---|---|---|
| `n8n/01-entrada.json` | Webhook `POST /webhook/opspilot/entrada` com `{cliente, mensagem, id}`. O `id` vira a `Idempotency-Key` | `POST /v1/requests` |
| `n8n/02-consulta.json` | Webhook `GET /webhook/opspilot/situacao?codigo=SOL-...&cliente=CLI-...`. Responde só se a solicitação for daquele cliente | `GET /v1/requests/{code}` |
| `n8n/03-aviso-de-desfecho.json` | A cada minuto, avisa o cliente do que mudou | `GET /v1/requests?status=...` |
| `n8n/04-aviso-de-aprovacao.json` | A cada minuto, avisa o financeiro do que parou em `awaiting_approval` | idem |
| `n8n/05-alerta-de-falha.json` | A cada minuto, avisa o suporte do que terminou em `failed` | idem |

As rotas que o n8n usa estão em [app/api/requests.py](../app/api/requests.py):

| Rota | Permissão | O que faz |
|---|---|---|
| `POST /v1/requests` | `requests:create` | Cria a solicitação e põe na fila. Exige `Idempotency-Key`. 202 quando cria, 200 quando é repetição |
| `GET /v1/requests` | `requests:read` | Lista por situação (`status`, pode repetir) e por `updated_after`, em ordem de atualização, até 100 |
| `GET /v1/requests/{SOL-...}` | `requests:read` | Uma solicitação, com `answer`: o que dizer ao cliente agora |

Os e-mails vão para o Mailpit, uma caixa falsa que recebe tudo e não entrega a ninguém. O n8n envia pela API HTTP
dele, então não existe credencial de SMTP.

## Como usar

Contra a pilha local (API na 8002), com uma chave criada para o n8n:

```bash
docker compose --profile n8n up -d mailpit
docker compose run --rm migrate python -m app.db.service_key   # mostra a chave uma vez
# ponha a chave em OPSPILOT_N8N_API_KEY no .env
.venv/Scripts/python scripts/n8n.py
```

Precisa de Node 20 ou mais novo. O script sobe o n8n por `npx`, numa pasta só dele, importa e publica os cinco fluxos. Os e-mails aparecem em
http://127.0.0.1:8025.

## Por que assim

- **O cliente vem no corpo, conferido pela API.** A chave de serviço é da integração, não de um cliente. O n8n informa
  o cliente (pelo remetente ou pelo formulário), e a API confere que ele existe e está ativo. O modelo nunca participa
  disso, então o invariante 2 continua valendo.
- **O canal vem da credencial, não do corpo.** Chave de serviço grava `n8n`; usuário grava `dashboard`. Quem chama não
  escolhe por onde diz ter chegado.
- **Idempotência por cliente.** A mesma chave com o mesmo conteúdo devolve a solicitação que já existe; com outro
  conteúdo, 409. O n8n pode reenviar depois de uma queda sem abrir um segundo atendimento. Solicitação, execução na
  fila e auditoria entram numa transação só.
- **A resposta depois de uma aprovação é do backend.** O texto do agente diz que o pedido "depende da análise de uma
  pessoa"; depois da decisão, `GET /v1/requests` monta o texto pela aprovação. Sem o motivo da recusa: a nota do
  aprovador é interna.
- **O e-mail do cliente só sai para quem tem `requests:read`.** O aviso de desfecho precisa dele. O fluxo de consulta,
  que responde para fora, nunca o devolve, e um teste confere isso no arquivo.
- **Endereço e chave vêm do ambiente.** Nenhum segredo fica nos arquivos, e um teste confere. O custo é
  `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`: qualquer fluxo daquela instância lê qualquer variável dela. Por isso o n8n roda
  com uma pasta e um processo só deste projeto, e o teste confere que os fluxos só leem as três variáveis do OpsPilot.
- **Cursor por fluxo, avançado só depois de enviar.** Cada fluxo agendado guarda o `updated_at` da última solicitação
  avisada. Se um envio falha, a execução para antes de avançar: um aviso pode sair duas vezes, mas nenhum se perde.
  Na primeira execução, o cursor olha 15 minutos para trás.
- **n8n pelo `npx`, não pelo Docker.** Importar os fluxos pelo Docker exigiria uma imagem própria. O `npx n8n@2.43.5`
  com uma pasta isolada importa e publica pela CLI, sem conta e sem abrir o editor.

## O que os testes provam

**Sem n8n, em todo `verificar.sh`:** as rotas (`tests/integration/test_requests_api.py`: fila, idempotência, canal,
permissões, entrada hostil) e os arquivos dos fluxos (`tests/unit/test_n8n_workflows.py`: nenhum segredo, toda
chamada para um endereço do ambiente, a chave da API nunca indo ao Mailpit, a consulta sem o e-mail do cliente).

**Com o n8n de verdade** (`scripts/n8n.py --testes`, 6 testes, todos passaram):

- a entrada cria a solicitação com canal `n8n`, e o reenvio com o mesmo `id` devolve a mesma;
- cliente inexistente e envio sem `id` dão 422 a quem chamou o webhook;
- a consulta só responde ao cliente dono, e recusa código malformado ou inexistente;
- o cliente recebe o desfecho uma vez só;
- **o cenário C pelo n8n:** o financeiro é avisado, o cliente recebe "depende da análise", um aprovador aprova, e o
  cliente recebe "a baixa manual da fatura FAT-5120 foi registrada";
- a falha do modelo vira alerta ao suporte, e o cliente não recebe nada.

Para rodá-los (banco de testes recriado, API na 8003, n8n numa pasta temporária, worker com o modelo falso):

```bash
docker compose --profile test up -d db-test
docker compose --profile n8n up -d mailpit
TEST_DATABASE_URL=postgresql+psycopg://opspilot:opspilot@127.0.0.1:5436/opspilot_test .venv/Scripts/python scripts/n8n.py --testes
```

O n8n leva por volta de 1 minuto e meio para registrar os webhooks antes de os testes começarem.

## Limites

- **Quem tiver a chave do n8n cria solicitação em nome de qualquer cliente.** Uma chave por cliente não combina com um
  n8n que atende todos.
- **O cliente na consulta não é autenticação.** `SOL-` e `CLI-` são sequenciais. Num sistema real, o aviso levaria um
  link com um token por solicitação.
- **Duas solicitações alteradas na mesma transação têm o mesmo `updated_at`.** Com o cursor em `>`, a segunda pode
  ficar sem aviso se as duas caírem em lotes diferentes. Hoje nenhuma transação altera duas.
- **O n8n não recebe e-mail de verdade.** A entrada é por webhook; ler uma caixa exigiria conta e credenciais.
- **Reiniciar o n8n reimporta os fluxos,** e o cursor volta a olhar 15 minutos para trás.
