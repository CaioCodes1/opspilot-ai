# Banco de dados

PostgreSQL 18 com a imagem `pgvector/pgvector`. Os modelos estão em
[app/db/models.py](../app/db/models.py) e a migração em [alembic/versions](../alembic/versions).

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
| `invoices` | Faturas e pagamentos fictícios | Não é integração com gateway: é uma tabela local |
| `requests` | Solicitações recebidas | Única por cliente e chave de idempotência. Guarda o motivo do encaminhamento |
| `tickets` | Chamados | `dedupe_key` impede abrir o mesmo chamado duas vezes |
| `agent_runs` | Execuções do agente, e também a fila | Uma execução ativa por solicitação |
| `agent_steps` | Cada passo do agente | Somente inclusão |
| `approvals` | Pedidos de aprovação humana | Amarrados à ação exata por um hash. A API só altera as colunas da decisão |
| `action_history` | Trilha de auditoria | Somente inclusão |
| `users` | Funcionários | Só o hash da senha. A API apenas lê; desativar, nunca apagar |
| `api_keys` | Chaves de serviço do n8n | Só o hash da chave. A API altera apenas `revoked_at` |
| `knowledge_chunks` | Trechos da base de conhecimento, com o vetor | A API só lê. Única tabela que é apagada e refeita: a origem são os arquivos versionados. Ver [docs/conhecimento.md](conhecimento.md) |

A autenticação está explicada em [autenticacao.md](autenticacao.md), a base de conhecimento em
[conhecimento.md](conhecimento.md) e a decisão sobre as aprovações em [aprovacoes.md](aprovacoes.md).

## As decisões, e por quê

**Dois papéis no banco.** O dono (`opspilot`) altera o esquema, e só o serviço `migrate` recebe
essa credencial. A API e o worker usam `opspilot_app`, sem superusuário, sem `DELETE` em nenhuma
tabela e só com leitura em clientes e faturas. Assim, um defeito na aplicação não consegue apagar
dados nem alterar um valor financeiro, seja qual for o comando que ela envie. Superusuário
ignoraria tudo isso. A única alteração de fatura é a baixa aprovada, e ela passa pela função
`execute_settlement`, que confere a aprovação antes ([aprovacoes.md](aprovacoes.md)).

**A senha não fica na migração.** A migração, versionada no Git, cria o papel sem login. O
`app.db.migrate` ativa o papel depois, com a senha vinda do ambiente.

**A auditoria é imutável por gatilho.** O dono do banco tem todos os privilégios, e o gatilho
recusa `UPDATE`, `DELETE` e `TRUNCATE` até para ele. **Limitação:** um superusuário ainda consegue
desligar o gatilho. Quem administra o servidor precisa ser outra pessoa, ou os registros precisam
ser copiados para fora, para que a trilha resista a isso.

**Toda chave estrangeira usa `RESTRICT`.** Nada é apagado aqui. `SET NULL` seria executado como um
`UPDATE`, que o gatilho recusaria, e ficaria como uma regra escrita que nunca poderia rodar.

**Código legível separado do identificador.** O UUID nunca sai do backend. O agente e o cliente só
veem `CH-1042`, gerado a partir do número. Os dados fictícios usam números fixos, abaixo de 10000,
para os cenários de demonstração não mudarem; o banco gera os seguintes a partir de 10000.

**`Numeric` para dinheiro, nunca `float`.** E a data de pagamento precisa existir exatamente quando
a fatura está paga: um `CHECK` garante isso.

**Fatura vencida não é um estado.** É uma fatura pendente com vencimento no passado. Guardar isso
exigiria um job para atualizar a coluna, e ela mentiria sempre que o job atrasasse.

**Enums como texto com `CHECK`, não `ENUM` do Postgres.** Um `ENUM` nativo não permite remover
valores. O preço é que o `alembic check` não compara `CHECK`, então um teste próprio confere se os
valores do Python e os do banco são os mesmos.

**O autor de uma decisão é obrigatório.** Um `CHECK` exige `decided_by_id` quando a aprovação é
aprovada, rejeitada ou executada. `expired` fica de fora: quem expira um pedido é o relógio, não uma
pessoa. O nome da restrição precisa vir depois de `ck_approvals_decided_has_date` em ordem alfabética,
porque o PostgreSQL acusa a primeira que falhar, e os testes procuram o nome dela.

**Predicados literais nos índices parciais.** Com parâmetro, um `ON CONFLICT` passa nas 10 primeiras
execuções e falha na 11ª da mesma conexão, quando o PostgreSQL muda de plano. O teste repete o
comando 15 vezes para cobrir isso.

## Os dados fictícios

`python -m app.db.seed` pode rodar várias vezes sem duplicar nada, e recusa o ambiente de produção.

| Cenário | Dados |
|---|---|
| A: status do chamado | `CH-1042`, em andamento, do `CLI-1001` |
| B: "paguei, mas consta pendente" | `FAT-3001`, vencida, sem pagamento, do `CLI-1001` |
| C: pedido de baixa | `FAT-5120`, pendente, do `CLI-1002` |
| Isolamento entre clientes | `CH-2210` é do `CLI-1002` e nunca pode aparecer para o `CLI-1001` |

O seed **não** cria solicitações, execuções nem aprovações. O dashboard calcula seus indicadores a
partir dessas tabelas, e semeá-las seria fabricar resultado.

## O que ainda falta

- **Concorrência real:** a fila e o `SKIP LOCKED` só existem como esquema. Entram com o worker, na
  etapa 7.
- **Cifragem em repouso e retenção de dados:** fora do escopo da demonstração.
