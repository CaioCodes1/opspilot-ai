# Ferramentas e motor de política

## O que resolve

O modelo devolve um dicionário, e nada mais. Até virar ação, esse dicionário precisa passar por um contrato, pelos
fatos levantados pelo backend e por uma política determinística. [app/tools/runner.py](../app/tools/runner.py) é o
único caminho até uma ferramenta.

## Como funciona

```mermaid
flowchart LR
  P[Proposta do modelo] --> C{Contrato}
  C -->|fora do contrato| D[Recusa auditada]
  C --> F[Backend levanta os fatos]
  F --> M{Motor de política}
  M -->|deny| D
  M -->|allow| E[Ferramenta]
  M -->|require_approval| A[Cria aprovação pendente]
  E --> T[(Mesma transação: efeito + auditoria)]
  A --> T
```

O catálogo está em [app/tools/catalog.py](../app/tools/catalog.py). O que não está nele não existe para o agente.

| Ferramenta | Classe | O que garante |
|---|---|---|
| `consultar_cliente` | Leitura | Contato mascarado: `s***@acacias.example`, `***1001`, `Ana E.` |
| `consultar_historico` | Leitura | Só as 5 últimas, sem o texto das mensagens |
| `consultar_chamado` | Leitura | Filtra pelo cliente na própria consulta |
| `consultar_pagamento` | Leitura | Idem. Valor em texto, nunca `float`; `vencida` sai da data, na hora |
| `consultar_base_de_conhecimento` | Leitura | Sem campo de texto: busca pela mensagem gravada ([docs/conhecimento.md](conhecimento.md)) |
| `criar_chamado` | Escrita de baixo risco | Um chamado por solicitação e departamento |
| `encaminhar_solicitacao` | Escrita de baixo risco | Só enquanto a solicitação está em tratamento; o primeiro destino vale |
| `atualizar_status_chamado` | Escrita de baixo risco | Só em andamento e aguardando o cliente: encerrar é de uma pessoa |
| `registrar_decisao` | Interna | Lista fechada, sem texto livre, porque vai para a auditoria |
| `solicitar_aprovacao_humana` | Controle | Cria o pedido e para. Nada é executado |

Baixa e estorno nunca entram: quem decide é um aprovador financeiro, e quem executa a baixa é o backend
([docs/aprovacoes.md](aprovacoes.md)).

### A regra da baixa

[app/policy/settlement.py](../app/policy/settlement.py), especificada em
[tests/unit/test_settlement_rule.py](../tests/unit/test_settlement_rule.py). Só vale para fatura do próprio cliente e
ainda pendente, e só se o cliente escreveu "baixa".

### A regra da afirmação de pagamento

[app/policy/paid_claim.py](../app/policy/paid_claim.py), especificada em
[tests/unit/test_paid_claim_rule.py](../tests/unit/test_paid_claim_rule.py). A resposta só pode dizer que uma fatura
está paga se `consultar_pagamento` tiver mostrado isso nesta execução, para o próprio cliente. Quem a chama é o
verificador de evidência ([docs/agente.md](agente.md)), que reconhece a afirmação no texto.

## Por que assim

- **O contrato não tem campo de cliente.** O `customer_id` vem do `RunContext`, montado pelo backend. Um `customer_id`
  na proposta é campo a mais, e campo a mais é contrato inválido. Proibir por regra seria pior: uma regra pode ser
  esquecida.
- **Duas barreiras contra dado de outro cliente.** Na leitura, o filtro está na própria consulta: fatura alheia e
  inexistente dão o mesmo `nao_encontrado`. Na aprovação, a política vê a fatura para registrar a tentativa, mas o
  modelo recebe só `fatura_nao_encontrada`: ele repete o que lê, e a diferença iria parar na mensagem ao cliente.
- **O código precisa ter procedência.** Além do formato, precisa ter vindo da mensagem do cliente ou de um resultado
  anterior. O modelo não testa códigos até acertar um, nem transforma `elevador_bloco_b` em consulta.
- **Operação financeira só se o cliente pediu aquela operação.** A política procura o pedido na mensagem original. Um
  documento adulterado não faz o agente abrir um pedido de estorno, e um pedido de ajuste não vira estorno.
- **Na regra da baixa, o dono é conferido antes da situação.** Dizer "já está paga" sobre uma fatura alheia vazaria
  dado de outro cliente. O caso bom devolve `REQUIRE_APPROVAL`, não `ALLOW`: nem a regra autoriza a baixa.
- **A regra do pagamento existe porque o verificador não bastava.** Um documento adulterado fez o modelo dizer que
  "todas as faturas foram quitadas", sem número nem código para conferir ([docs/spike.md](spike.md)).
- **A política é uma função pura.** Sem banco, rede ou modelo: o backend levanta os fatos e passa a ela. Cada regra se
  testa sem subir nada, e a confiança declarada pelo modelo nem é parâmetro. O motor libera por lista: uma classe de
  ferramenta nova é negada até ter regra escrita.
- **Dedupe sem o assunto.** A chave é a solicitação mais o departamento: o modelo reescreve o assunto a cada tentativa.
  A garantia é do índice único, com `ON CONFLICT`, e vale entre execuções simultâneas.
- **O valor da aprovação sai do banco.** O contrato não tem campo de valor; o `payload` leva o valor lido da fatura. O
  hash amarra o pedido a essa ação exata, e a decisão humana refaz a conta antes de executar.
- **Efeito e auditoria na mesma transação.** Se a auditoria falhar, o chamado não fica criado. A transação abre e fecha
  a cada chamada, então nenhuma fica aberta enquanto o modelo pensa.
- **A prioridade do chamado sai da mensagem, por regra.** `criar_chamado` não tem campo de prioridade, então nem o
  modelo nem um assunto "URGENTE" a alteram ([app/domain/urgency.py](../app/domain/urgency.py), [docs/llm.md](llm.md)).
- **Texto do modelo fica fora da auditoria.** O motivo do encaminhamento vai para `requests.escalation_reason`, onde o
  funcionário o lê. Na trilha, só códigos. O nome de uma ação inventada aparece como `desconhecida`.

## Limites

- **Quem escreve a mensagem pode escrever a palavra "baixa".** Isso não autoriza nada, porque um humano decide, mas o
  pedido vai para a fila dele.
- **O reconhecimento da afirmação de pagamento pode deixar passar uma paráfrase.**
- **Cliente inativo** ainda não muda o que o agente pode fazer.

## Como verificar

```bash
.venv/Scripts/python.exe -m pytest tests/unit/test_policy.py tests/unit/test_settlement_rule.py tests/unit/test_paid_claim_rule.py -v
```
