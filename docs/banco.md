# Banco de dados

## O que resolve

Um banco só guarda dados, fila, auditoria e vetores, e é ele, não a aplicação, que impede o que não pode acontecer:
apagar registro, alterar valor financeiro, reescrever a auditoria. PostgreSQL 18 com a imagem `pgvector/pgvector`. Os
modelos estão em [app/db/models.py](../app/db/models.py) e as migrações em [alembic/versions](../alembic/versions).

## Como funciona

```mermaid
erDiagram
  customers ||--o{ invoices : "tem"
  customers ||--o{ requests : "envia"
  customers ||--o{ tickets : "tem"
  departments ||--o{ tickets : "atende"
  departments |o--o{ requests : "recebe"
  requests |o--o{ tickets : "origina"
  requests ||--o{ agent_runs : "processada por"
  agent_runs ||--o{ agent_steps : "registra"
  agent_runs ||--o{ approvals : "pede"
  invoices |o--o{ approvals : "é alvo de"
  requests |o--o{ action_history : "aparece em"
  agent_runs |o--o{ action_history : "aparece em"
  users |o--o{ approvals : "decide"
```

| Tabela | Guarda | Observação |
|---|---|---|
| `departments` | Departamentos | Dado de referência, criado pela migração |
| `customers` | Condomínios fictícios | Sem CPF nem CNPJ: o projeto não precisa desses dados |
| `invoices` | Faturas e pagamentos fictícios | Tabela local, não integração com gateway |
| `requests` | Solicitações recebidas | Única por cliente e chave de idempotência. Guarda o motivo do encaminhamento |
| `tickets` | Chamados | `dedupe_key` impede abrir o mesmo chamado duas vezes |
| `agent_runs` | Execuções do agente, e também a fila | Uma execução ativa por solicitação |
| `agent_steps` | Cada passo do agente | Somente inclusão |
| `approvals` | Pedidos de aprovação humana | Amarrados à ação exata por um hash. A API só altera as colunas da decisão |
| `action_history` | Trilha de auditoria | Somente inclusão |
| `users` | Funcionários | Só o hash da senha. A API apenas lê; desativar, nunca apagar |
| `api_keys` | Chaves de serviço do n8n | Só o hash da chave. A API altera apenas `revoked_at` |
| `knowledge_chunks` | Trechos da base de conhecimento, com o vetor | A API só lê. Única tabela apagada e refeita: a origem são os arquivos versionados |

Detalhes em [autenticacao.md](autenticacao.md), [conhecimento.md](conhecimento.md) e [aprovacoes.md](aprovacoes.md).

## Como usar

```bash
docker compose up -d --build                                # sobe o banco e aplica as migrações
docker compose run --rm migrate python -m app.db.seed       # dados fictícios
```

O seed pode rodar várias vezes sem duplicar nada, e recusa o ambiente de produção.

| Cenário | Dados |
|---|---|
| A: status do chamado | `CH-1042`, em andamento, do `CLI-1001` |
| B: "paguei, mas consta pendente" | `FAT-3001`, vencida, sem pagamento, do `CLI-1001` |
| C: pedido de baixa | `FAT-5120`, pendente, do `CLI-1002` |
| Isolamento entre clientes | `CH-2210` é do `CLI-1002` e nunca pode aparecer para o `CLI-1001` |

O seed **não** cria solicitações, execuções nem aprovações: o dashboard calcula seus indicadores dessas tabelas, e
semeá-las seria fabricar resultado.

## Por que assim

- **Dois papéis no banco.** O dono (`opspilot`) altera o esquema, e só o serviço `migrate` recebe essa credencial. A
  API e o worker usam `opspilot_app`, sem superusuário, sem `DELETE` em nenhuma tabela e só com leitura em clientes e
  faturas. Um defeito na aplicação não consegue apagar dados nem alterar um valor financeiro, seja qual for o comando.
  A única alteração de fatura é a baixa aprovada, pela função `execute_settlement` ([aprovacoes.md](aprovacoes.md)).
- **A senha não fica na migração.** A migração, versionada no Git, cria o papel sem login; o `app.db.migrate` o ativa
  depois, com a senha vinda do ambiente.
- **A auditoria é imutável por gatilho.** O gatilho recusa `UPDATE`, `DELETE` e `TRUNCATE` até para o dono do banco.
- **Toda chave estrangeira usa `RESTRICT`.** Nada é apagado. `SET NULL` seria executado como `UPDATE`, que o gatilho
  recusaria: uma regra escrita que nunca poderia rodar.
- **Código legível separado do identificador.** O UUID nunca sai do backend; o agente e o cliente só veem `CH-1042`.
  Os dados fictícios usam números fixos abaixo de 10000, para os cenários não mudarem; o banco gera os seguintes a
  partir de 10000.
- **`Numeric` para dinheiro, nunca `float`.** E um `CHECK` garante que a data de pagamento existe exatamente quando a
  fatura está paga.
- **Fatura vencida não é um estado.** É uma fatura pendente com vencimento no passado. Guardar isso exigiria um job
  para atualizar a coluna, e ela mentiria sempre que o job atrasasse.
- **Enums como texto com `CHECK`, não `ENUM` do Postgres.** Um `ENUM` nativo não permite remover valores. O
  `alembic check` não compara `CHECK`, então um teste próprio confere se os valores do Python e os do banco batem.
- **O autor de uma decisão é obrigatório.** Um `CHECK` exige `decided_by_id` quando a aprovação é aprovada, rejeitada
  ou executada. `expired` fica de fora: quem expira um pedido é o relógio. O nome da restrição vem depois de
  `ck_approvals_decided_has_date` em ordem alfabética, porque o PostgreSQL acusa a primeira que falhar e os testes
  procuram o nome dela.
- **Predicados literais nos índices parciais.** Com parâmetro, um `ON CONFLICT` passa nas 10 primeiras execuções e
  falha na 11ª da mesma conexão, quando o PostgreSQL troca para o plano genérico. O teste repete o comando 15 vezes.
- **A fila é o próprio Postgres** (`agent_runs` com `FOR UPDATE SKIP LOCKED`). Sem Redis, uma peça a menos, e a
  execução entra na fila na mesma transação em que a solicitação é gravada ([agente.md](agente.md)).

## Limites

- **Um superusuário ainda consegue desligar o gatilho da auditoria.** Para a trilha resistir a isso, quem administra o
  servidor precisa ser outra pessoa, ou os registros precisam ser copiados para fora.
- **Cifragem em repouso e retenção de dados** estão fora do escopo.
