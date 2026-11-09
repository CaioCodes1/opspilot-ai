# Aprovações e execução

O agente nunca executa baixa, estorno nem ajuste. Ele só cria um pedido (`solicitar_aprovacao_humana`), e a
execução termina em `awaiting_approval`. Esta etapa fecha o cenário C: um aprovador financeiro decide pela API, e o
backend executa a baixa uma vez só, mesmo com clique duplo, dois aprovadores ao mesmo tempo ou dois pedidos para a
mesma fatura.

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

## As rotas

| Rota | Permissão | O que faz |
|---|---|---|
| `GET /v1/approvals?status=pending` | `approvals:read` | Lista os pedidos, com filtro opcional pela situação |
| `GET /v1/approvals/{APR-...}` | `approvals:read` | Um pedido |
| `POST /v1/approvals/{APR-...}/approve` | `approvals:decide` | Aprova. Corpo opcional: `{"note": "..."}` |
| `POST /v1/approvals/{APR-...}/reject` | `approvals:decide` | Recusa. O motivo é obrigatório: `{"note": "..."}` |

`approvals:decide` é só do aprovador financeiro. O administrador lê, mas não decide, e nenhuma chave de serviço chega
a ter essa permissão (`docs/autenticacao.md`).

| Resposta | Quando |
|---|---|
| 200 | Decidido. O corpo é o pedido como ficou: `executed`, `approved` ou `rejected` |
| 403 | Sem a permissão, ou o usuário deixou de ser aprovador ativo depois de receber o token |
| 404 | Código inexistente |
| 409 `aprovação já decidida` | Alguém decidiu antes. Nada muda |
| 409 `aprovação vencida` | O prazo acabou ou a fatura mudou. O pedido **já foi** marcado como `expired`, e a solicitação foi para o financeiro |
| 422 | Código fora do formato `APR-n`, ou corpo inválido |

## As decisões, e por quê

**A aplicação continua sem poder alterar fatura.** `opspilot_app` só tem `SELECT` em `invoices`, desde a etapa 3. A
baixa passa por uma função do banco, `execute_settlement`, criada na migração `0005`. Ela roda com os privilégios
do dono (`SECURITY DEFINER`) e só altera a fatura se a aprovação:

- estiver `approved`, for de baixa e estiver dentro do prazo;
- tiver sido decidida por um usuário ativo com papel de aprovador financeiro;
- ainda descrever a fatura como ela está: mesmo código, mesmo cliente, mesmo valor, e a fatura ainda pendente.

O resultado: um defeito na aplicação, mandando o comando que for, não consegue mudar valor nenhum, baixar fatura já
paga nem cancelar fatura. **Limitação:** a aplicação pode inserir em `approvals`, porque o agente cria pedidos. Então
um defeito ainda conseguiria forjar um pedido, aprová-lo em nome de um aprovador existente e dar baixa numa fatura
pendente, pelo valor real dela. Fechar isso exigiria que a criação do pedido também passasse por uma função do banco,
ou que a decisão rodasse com outra credencial.

**A aplicação perdeu o `UPDATE` na tabela `approvals` inteira.** Agora só altera as colunas da decisão: `status`,
`decided_at`, `decided_by_id` e `decision_note`. Antes, um defeito poderia reescrever o `payload` de um pedido
pendente e apontá-lo para outra fatura. Também não consegue marcar um pedido como `executed`: o `CHECK` exige
`executed_at`, e essa coluna só a função grava.

**A função nasce fechada.** Toda função do PostgreSQL é executável por `PUBLIC` ao ser criada. A migração revoga isso e
concede só a `opspilot_app`. O `search_path` é fixo, porque uma função `SECURITY DEFINER` com o caminho aberto pode
ser desviada para uma tabela de mesmo nome em outro esquema.

**Duas decisões ao mesmo tempo acontecem uma depois da outra.** A decisão trava o pedido com `SELECT ... FOR UPDATE`
na mesma transação em que executa. A segunda espera a primeira terminar, encontra o pedido `executed` e recebe 409.
Testado com quatro aprovações simultâneas do mesmo pedido: uma executa e três recebem "já decidida".

**Dois pedidos para a mesma fatura também dão uma baixa só.** Quem garante é a função: o `UPDATE` exige a fatura
pendente, e o PostgreSQL reavalia essa condição depois de esperar a trava da linha. A segunda aprovação recebe `NULL`,
e o serviço marca o pedido como `expired`.

**Aprovar reconfere tudo; recusar, nada.** O pedido pode ter horas. Na hora de aprovar, o serviço confere:

1. o prazo, de 24 horas desde o pedido;
2. o hash, refeito com a fatura como ela está agora, o que pega valor ou dono alterados;
3. a regra da fatura (`invoice_allows`, a mesma que o motor de política usou), o que pega fatura paga por outro caminho
   no meio-tempo, porque a situação da fatura não está no hash.

Recusar não executa nada, então não há o que reconferir.

**O motivo do vencimento vai para a auditoria.** São três: `prazo_vencido`, `fatura_alterada` e `fatura_nao_pendente`.

**Por que o pedido que perdeu a validade vira `expired`, e não erro.** Ele não vai mais valer, e deixá-lo pendente faria
o aprovador tentar de novo. A solicitação vai para o financeiro, com um texto fixo explicando o motivo, porque alguém
ainda precisa responder ao cliente.

**O papel é reconferido dentro da transação.** O token vale por um tempo, e o aprovador pode ter sido desativado nesse
intervalo. O serviço só aceita um usuário ativo, com papel de aprovador, lido do banco na transação da decisão.

**Só a baixa é executada aqui.** O estorno devolveria dinheiro por um banco que este sistema não tem. O ajuste precisa
de um valor novo, e o pedido não traz esse valor: o contrato da ferramenta não tem campo de valor, de propósito. Os
dois ficam `approved`, que já registra a autorização humana, e a solicitação segue para o financeiro com a explicação.

**Como fica a solicitação.** A baixa executada e a recusa terminam em `resolved`. O estorno ou ajuste aprovado e o
pedido vencido terminam em `escalated`, no financeiro. O serviço só muda a solicitação que ainda espera esta decisão,
porque outra situação foi dada depois por alguém, e vale mais que esta. Quem decidiu fica na aprovação: o dashboard da
etapa 11 precisa separar "resolvido sem humano" de "resolvido com aprovação".

**O hash ficou num módulo próprio.** `app/domain/approval.py` monta o `payload` e calcula o hash. É o mesmo código
quando o agente pede e quando o humano aprova, então não há como os dois cálculos divergirem.

## O que os testes provam

`tests/integration/test_approvals.py`, contra o PostgreSQL real e com o papel real da aplicação:

- **Cenário C completo:** a aprovação deixa a fatura paga, com data, a solicitação `resolved`, e a auditoria com o
  aprovador como autor.
- **Execução única:** aprovar de novo devolve 409; quatro aprovações simultâneas executam uma; dois pedidos da mesma
  fatura aprovados juntos dão uma baixa e um `expired`.
- **Reconferência:** prazo vencido, valor alterado, fatura paga por fora e estorno com valor alterado não executam.
- **Recusa e estorno:** a recusa exige motivo e não mexe na fatura; o estorno aprovado também não.
- **Papéis:** operador, leitor e administrador recebem 403, e a guarda registra a tentativa. O serviço sozinho também
  recusa quem não é aprovador.
- **Banco:** a função recusa pedido pendente, aprovador falso e estorno, e devolve `NULL` com o valor alterado. Não é
  executável por `PUBLIC`. A aplicação não altera `payload`, hash, fatura, ação, prazo nem `executed_at` de um pedido.

**Defeitos reintroduzidos:** 18, um por vez. Os testes pegaram todos. Na primeira rodada, dois escaparam:

- A conferência de valor dentro da função nunca era exercitada, porque o serviço pegava a mudança antes. Agora há um
  teste que chama a função direto.
- A rota aberta ao administrador passava, porque o serviço recusava do mesmo jeito. Agora o teste confere o registro
  de acesso negado, que só a guarda da rota grava.

## O que não está provado

- **A notificação ao cliente veio na etapa 10.** O n8n avisa a baixa, a recusa e o pedido vencido pelo texto
  que `GET /v1/requests` monta a partir da aprovação ([docs/n8n.md](n8n.md)).
- **Um aprovador consegue aprovar o que ele mesmo pediu?** Hoje quem pede é sempre o agente, então a pergunta não
  existe. Se um funcionário puder criar pedidos, falta a regra de que quem pede não aprova.
- **Pedido vencido continua `pending` até alguém tentar decidir.** Nenhum processo varre os vencidos. A lista mostra o
  `expires_at`, e a decisão marca o pedido como `expired` na hora.
- **Estorno e ajuste aprovados não têm como ser marcados como feitos.** Ficam `approved`. Registrar a execução manual
  exigiria outra rota, e nenhuma etapa do plano pede isso ainda.
- **A concorrência foi testada com quatro conexões, numa máquina.** É o mecanismo do PostgreSQL que garante, e o teste
  mostra que o código o usa. Não é um teste de carga.

## Como verificar

```bash
docker-compose --profile test up -d db-test
sh scripts/verificar.sh
```

Só esta etapa:

```bash
.venv/Scripts/python.exe -m pytest tests/integration/test_approvals.py -v
```
