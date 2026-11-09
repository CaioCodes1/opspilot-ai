# Workflows do n8n

O n8n é a ponta de fora: recebe a mensagem do condomínio, consulta a situação e avisa as pessoas. Ele
não decide nada. Fala com a API por uma chave de serviço com dois escopos, `requests:create` e
`requests:read`, então não lê aprovações, não aprova, não lê a auditoria e não cria outras chaves.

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

## Os cinco fluxos

| Arquivo | O que faz | Chama |
|---|---|---|
| `n8n/01-entrada.json` | Webhook `POST /webhook/opspilot/entrada` com `{cliente, mensagem, id}`. O `id` vira a `Idempotency-Key` | `POST /v1/requests` |
| `n8n/02-consulta.json` | Webhook `GET /webhook/opspilot/situacao?codigo=SOL-...&cliente=CLI-...`. Responde situação e resposta, só se a solicitação for daquele cliente | `GET /v1/requests/{code}` |
| `n8n/03-aviso-de-desfecho.json` | A cada minuto, avisa o cliente do que mudou: resolvida, aguardando informação, aguardando aprovação, com a equipe ou recusada | `GET /v1/requests?status=...` |
| `n8n/04-aviso-de-aprovacao.json` | A cada minuto, avisa o financeiro do que parou em `awaiting_approval` | idem |
| `n8n/05-alerta-de-falha.json` | A cada minuto, avisa o suporte do que terminou em `failed` | idem |

Os e-mails vão para o Mailpit, uma caixa falsa que recebe tudo e não entrega nada a ninguém. O n8n
envia pela API HTTP dele, então não existe credencial de SMTP em lugar nenhum.

## As rotas que o n8n usa

Criadas nesta etapa, porque o n8n precisa delas. Estão em [app/api/requests.py](../app/api/requests.py).

| Rota | Permissão | O que faz |
|---|---|---|
| `POST /v1/requests` | `requests:create` | Cria a solicitação e põe na fila. Exige o cabeçalho `Idempotency-Key`. 202 quando cria, 200 quando é repetição |
| `GET /v1/requests` | `requests:read` | Lista por situação (`status`, pode repetir) e por `updated_after`, em ordem de atualização, até 100 |
| `GET /v1/requests/{SOL-...}` | `requests:read` | Uma solicitação, com `answer`: o que dizer ao cliente agora |

## As decisões, e por quê

**De onde vem o cliente.** Este era o ponto aberto desde a etapa 4: a chave de serviço é da integração, não
de um cliente. Escolhido: o n8n informa o cliente no corpo, e a API confere que ele existe e está ativo.
É o que a integração consegue saber, pelo remetente do e-mail ou pelo formulário do condomínio. O modelo
nunca participa disso, então o invariante 2 continua valendo: o `customer_id` do agente vem do contexto
montado pelo backend. **Limitação:** quem tiver a chave do n8n cria solicitação em nome de qualquer
cliente. A alternativa, uma chave por cliente, não combina com um n8n que atende todos.

**O canal vem da credencial, não do corpo.** Chave de serviço grava `n8n`; usuário grava `dashboard`. O
corpo nem aceita o campo: quem chama não escolhe por onde diz ter chegado.

**Idempotência por cliente.** A mesma chave com o mesmo conteúdo devolve a solicitação que já existe, com
200. Com outro conteúdo, 409. Assim o n8n pode reenviar depois de uma queda sem abrir um segundo
atendimento. Solicitação, execução na fila e auditoria entram numa transação só.

**A resposta ao cliente depois de uma aprovação é do backend.** O texto do agente nesse ponto diz que o
pedido "depende da análise de uma pessoa". Depois que alguém decide, isso ficou velho, então
`GET /v1/requests` monta o texto pela aprovação: baixa registrada, aprovado, não aprovado ou não
concluído. Sem o motivo da recusa: a nota do aprovador é interna.

**O e-mail do cliente sai na leitura, para quem tem `requests:read`.** O aviso de desfecho precisa dele.
É dado pessoal exposto à equipe e à chave do n8n. O fluxo de consulta, que responde para fora, nunca o
devolve, e um teste confere isso no arquivo.

**Os fluxos leem endereço e chave do ambiente.** Nenhum segredo fica nos arquivos, e um teste confere:
nem credencial, nem chave, nem token, e toda chamada à API leva a chave pelo `$env`. O custo é
`N8N_BLOCK_ENV_ACCESS_IN_NODE=false`: qualquer fluxo daquela instância lê qualquer variável dela. Por
isso o n8n roda com uma pasta e um processo só deste projeto, e o teste também confere que os fluxos só
leem as três variáveis do OpsPilot.

**Cursor por fluxo, avançado só depois de enviar.** Cada fluxo agendado guarda o `updated_at` da última
solicitação avisada, nos dados estáticos do próprio fluxo. Se um envio falhar, a execução para antes de
avançar. Então um aviso pode sair duas vezes, mas nenhum se perde. Na primeira execução, o cursor olha
15 minutos para trás.

**n8n pelo `npx`, não pelo Docker.** Importar os fluxos
pelo Docker exigiria uma imagem própria. O `npx n8n@2.43.5` com uma pasta isolada já foi testado aqui, e
importa e publica os fluxos pela CLI, sem conta e sem abrir o editor.

## O que os testes provam

**Sem n8n, em todo `verificar.sh`:** as rotas (`tests/integration/test_requests_api.py`): fila, idempotência,
canal, permissões, entrada hostil, leitura depois do worker e o comando que cria a chave. E os arquivos dos
fluxos (`tests/unit/test_n8n_workflows.py`): cinco fluxos, nenhum segredo, toda chamada para um endereço
do ambiente, a chave da API nunca indo ao Mailpit, a consulta sem o e-mail do cliente.

**Com o n8n de verdade (`scripts/n8n.py --testes`), medido em 09/11/2026:** 6 testes, 6 passaram, em 4 min
24 s, depois de o n8n levar 82 s para registrar os webhooks. Eles provam:

- a entrada cria a solicitação com canal `n8n`, e o reenvio com o mesmo `id` devolve a mesma;
- a recusa da API chega a quem chamou o webhook: cliente inexistente e envio sem `id` dão 422;
- a consulta só responde ao cliente dono, e recusa código malformado ou inexistente;
- o cliente recebe o desfecho uma vez só: depois de mais uma volta do agendamento, continua um e-mail;
- **o cenário C pelo n8n:** o financeiro recebe o aviso, o cliente recebe "depende da análise", um
  aprovador aprova, e o cliente recebe "a baixa manual da fatura FAT-5120 foi registrada";
- a falha do modelo vira alerta ao suporte, e o cliente não recebe nada.

**Defeitos reintroduzidos nos fluxos:** 2, um por vez, e os dois foram pegos. Um cursor que não é
gravado repete o aviso ao cliente, e uma consulta que não confere o dono responde a outro cliente.

**Memória:** o n8n chegou a 760 MB e a API com o worker de teste a 312 MB.

## O que não está provado

- **O cliente na consulta não é autenticação.** `SOL-` e `CLI-` são sequenciais. Num sistema real, o
  aviso levaria um link com um token por solicitação.
- **Duas solicitações alteradas na mesma transação têm o mesmo `updated_at`.** Com o cursor em `>`,
  a segunda pode ficar sem aviso se as duas caírem em lotes diferentes. Hoje nenhuma transação altera duas.
- **O n8n não recebe e-mail de verdade.** A entrada é por webhook. Ler uma caixa de e-mail exigiria
  uma conta e credenciais, que este projeto não tem.
- **Reiniciar o modo normal reimporta os fluxos,** e o cursor volta a olhar 15 minutos para trás.

## Como rodar

Os testes de ponta a ponta sobem tudo de forma descartável: banco de testes recriado, API na porta
8003, n8n numa pasta temporária. Eles rodam o worker com o modelo falso e desligam tudo no fim.

```bash
docker-compose --profile test up -d db-test
docker-compose --profile n8n up -d mailpit
TEST_DATABASE_URL=postgresql+psycopg://opspilot:opspilot@127.0.0.1:5436/opspilot_test .venv/Scripts/python scripts/n8n.py --testes
```

Contra a pilha local (API na 8002), com uma chave criada para o n8n:

```bash
docker-compose run --rm migrate python -m app.db.service_key   # mostra a chave uma vez
# ponha a chave em OPSPILOT_N8N_API_KEY no .env
.venv/Scripts/python scripts/n8n.py
```

Os e-mails aparecem em http://127.0.0.1:8025.
