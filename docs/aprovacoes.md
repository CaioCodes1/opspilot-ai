# Aprovações e execução

## O que resolve

O agente nunca executa baixa, estorno nem ajuste. Ele só cria um pedido (`solicitar_aprovacao_humana`), e a
execução termina em `awaiting_approval`. Um aprovador financeiro decide pela API, e o backend executa a baixa uma
vez só, mesmo com clique duplo, dois aprovadores ao mesmo tempo ou dois pedidos para a mesma fatura.

## Como funciona

```mermaid
flowchart TD
  P[Pedido pendente] --> D{Aprovador decide}
  D -->|Recusa, com motivo| R[rejected; solicitação resolved]
  D -->|Aprova| C{Reconfere: prazo, hash refeito, regra da fatura}
  C -->|Não vale mais| E[expired; solicitação vai ao financeiro]
  C -->|Vale, é baixa| F[execute_settlement no banco]
  C -->|Vale, é estorno ou ajuste| A[approved; solicitação vai ao financeiro]
  F -->|Fatura confere| X[executed; fatura paga; solicitação resolved]
  F -->|Fatura mudou no meio| E
```

A baixa passa por uma função do banco, `execute_settlement` (migração `0005`), que roda com os privilégios do dono
(`SECURITY DEFINER`) e só altera a fatura se a aprovação:

- estiver `approved`, for de baixa e estiver dentro do prazo;
- tiver sido decidida por um usuário ativo com papel de aprovador financeiro;
- ainda descrever a fatura como ela está: mesmo código, cliente e valor, e a fatura ainda pendente.

Ao aprovar, o serviço reconfere três coisas: o prazo de 24 horas desde o pedido; o hash, refeito com a fatura como
está agora (pega valor ou dono alterados); e a regra da fatura (`invoice_allows`, a mesma do motor de política), que
pega fatura paga por outro caminho. O motivo do vencimento vai para a auditoria: `prazo_vencido`, `fatura_alterada`
ou `fatura_nao_pendente`.

| Desfecho do pedido | Solicitação |
|---|---|
| Baixa executada, ou recusa | `resolved` |
| Estorno ou ajuste aprovado, ou pedido vencido | `escalated`, no financeiro, com texto fixo do motivo |

## Como usar

| Rota | Permissão | O que faz |
|---|---|---|
| `GET /v1/approvals?status=pending` | `approvals:read` | Lista os pedidos, com filtro opcional pela situação |
| `GET /v1/approvals/{APR-...}` | `approvals:read` | Um pedido |
| `POST /v1/approvals/{APR-...}/approve` | `approvals:decide` | Aprova. Corpo opcional: `{"note": "..."}` |
| `POST /v1/approvals/{APR-...}/reject` | `approvals:decide` | Recusa. O motivo é obrigatório: `{"note": "..."}` |

`approvals:decide` é só do aprovador financeiro. O administrador lê, mas não decide, e nenhuma chave de serviço tem
essa permissão ([docs/autenticacao.md](autenticacao.md)).

| Resposta | Quando |
|---|---|
| 200 | Decidido. O corpo é o pedido como ficou: `executed`, `approved` ou `rejected` |
| 403 | Sem a permissão, ou o usuário deixou de ser aprovador ativo depois de receber o token |
| 404 | Código inexistente |
| 409 `aprovação já decidida` | Alguém decidiu antes. Nada muda |
| 409 `aprovação vencida` | O prazo acabou ou a fatura mudou. O pedido **já foi** marcado como `expired` |
| 422 | Código fora do formato `APR-n`, ou corpo inválido |

## Por que assim

- **A aplicação não pode alterar fatura.** `opspilot_app` só tem `SELECT` em `invoices`. Um defeito na aplicação,
  mandando o comando que for, não consegue mudar valor, baixar fatura já paga nem cancelar fatura.
- **Em `approvals`, a aplicação só altera as colunas da decisão** (`status`, `decided_at`, `decided_by_id`,
  `decision_note`). Sem isso, um defeito poderia reescrever o `payload` de um pedido pendente e apontá-lo para outra
  fatura. Também não marca `executed`: o `CHECK` exige `executed_at`, que só a função grava.
- **A função nasce fechada.** Toda função do PostgreSQL é executável por `PUBLIC` ao ser criada; a migração revoga e
  concede só a `opspilot_app`. O `search_path` é fixo, porque uma função `SECURITY DEFINER` com o caminho aberto pode
  ser desviada para uma tabela de mesmo nome em outro esquema.
- **Duas decisões ao mesmo tempo acontecem uma depois da outra.** A decisão trava o pedido com `SELECT ... FOR UPDATE`
  na transação em que executa. A segunda espera, encontra o pedido `executed` e recebe 409.
- **Dois pedidos para a mesma fatura dão uma baixa só.** O `UPDATE` da função exige a fatura pendente, e o PostgreSQL
  reavalia a condição depois de esperar a trava da linha. A segunda aprovação recebe `NULL` e vira `expired`.
- **Aprovar reconfere tudo; recusar, nada.** O pedido pode ter horas. Recusar não executa nada.
- **Pedido sem validade vira `expired`, não erro.** Deixá-lo pendente faria o aprovador tentar de novo, e alguém ainda
  precisa responder ao cliente.
- **O papel é reconferido dentro da transação.** O token vale 15 minutos e o aprovador pode ter sido desativado nesse
  intervalo.
- **Só a baixa é executada.** O estorno devolveria dinheiro por um banco que este sistema não tem. O ajuste precisa de
  um valor novo, e o contrato da ferramenta não tem campo de valor, de propósito. Os dois ficam `approved`, que já
  registra a autorização humana.
- **Só muda a solicitação que ainda espera esta decisão.** Outra situação dada depois por alguém vale mais.
- **O hash mora num módulo só** (`app/domain/approval.py`). É o mesmo código quando o agente pede e quando o humano
  aprova, então os dois cálculos não divergem.

## O que os testes provam

`tests/integration/test_approvals.py`, contra o PostgreSQL real e com o papel real da aplicação:

- **Cenário C completo:** a fatura fica paga, com data, a solicitação `resolved`, e a auditoria com o aprovador como autor.
- **Execução única:** aprovar de novo devolve 409; quatro aprovações simultâneas executam uma; dois pedidos da mesma
  fatura aprovados juntos dão uma baixa e um `expired`.
- **Reconferência:** prazo vencido, valor alterado, fatura paga por fora e estorno com valor alterado não executam.
- **Papéis:** operador, leitor e administrador recebem 403, e a guarda registra a tentativa.
- **Banco:** a função recusa pedido pendente, aprovador falso e estorno, e devolve `NULL` com o valor alterado. Não é
  executável por `PUBLIC`. A aplicação não altera `payload`, hash, fatura, ação, prazo nem `executed_at` de um pedido.

## Limites

- **Pedido forjado.** A aplicação pode inserir em `approvals`, porque o agente cria pedidos. Um defeito ainda conseguiria
  forjar um pedido, aprová-lo em nome de um aprovador existente e dar baixa numa fatura pendente, pelo valor real dela.
  Fechar isso exige que a criação do pedido também passe por uma função do banco, ou outra credencial para decidir.
- **Quem pede não aprova** não é regra hoje: quem pede é sempre o agente. Se um funcionário puder criar pedidos, falta.
- **Pedido vencido fica `pending` até alguém tentar decidir.** Nenhum processo varre os vencidos; a lista mostra o
  `expires_at`.
- **Estorno e ajuste aprovados não têm como ser marcados como feitos.** Exigiria outra rota.
- **Concorrência testada com quatro conexões.** O mecanismo é do PostgreSQL; o teste mostra que o código o usa. Não é
  teste de carga.

## Como verificar

```bash
docker compose --profile test up -d db-test
.venv/Scripts/python.exe -m pytest tests/integration/test_approvals.py -v
```
