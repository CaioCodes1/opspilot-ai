# Ferramentas e motor de política

O modelo devolve um dicionário, e nada mais. Até virar ação, esse dicionário passa por
[app/tools/runner.py](../app/tools/runner.py), o único caminho até uma ferramenta.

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

## O catálogo

Está em [app/tools/catalog.py](../app/tools/catalog.py). O que não está nele não existe para o agente.

| Ferramenta | Classe | O que garante |
|---|---|---|
| `consultar_cliente` | Leitura | Contato mascarado: `s***@acacias.example`, `***1001`, `Ana E.` |
| `consultar_historico` | Leitura | Só as 5 últimas, sem o texto das mensagens |
| `consultar_chamado` | Leitura | Filtra pelo cliente na própria consulta |
| `consultar_pagamento` | Leitura | Idem. Valor em texto, nunca `float`; `vencida` sai da data, na hora |
| `criar_chamado` | Escrita de baixo risco | Um chamado por solicitação e departamento |
| `encaminhar_solicitacao` | Escrita de baixo risco | Só enquanto a solicitação está em tratamento; o primeiro destino vale |
| `atualizar_status_chamado` | Escrita de baixo risco | Só em andamento e aguardando o cliente: encerrar é de uma pessoa |
| `registrar_decisao` | Interna | Lista fechada, sem texto livre, porque vai para a auditoria |
| `solicitar_aprovacao_humana` | Controle | Cria o pedido e para. Nada é executado |

`consultar_base_de_conhecimento` entra na etapa 8, com a base. Baixa e estorno nunca entram: quem os
executa, depois da aprovação, é o backend, na etapa 9.

## As decisões, e por quê

**O contrato não tem campo de cliente.** O `customer_id` vem do `RunContext`, montado pelo backend.
O modelo não tem onde escrevê-lo: um `customer_id` na proposta é campo a mais, e campo a mais é
contrato inválido. Proibir por regra seria pior, porque uma regra pode ser esquecida.

**Duas barreiras contra dado de outro cliente.** Na leitura, o filtro está na própria consulta: fatura
alheia e fatura inexistente dão o mesmo `nao_encontrado`, porque a linha nem chega a ser vista. Na
aprovação, a política vê a fatura para poder registrar a tentativa, mas o modelo recebe só
`fatura_nao_encontrada`. Ele repete o que lê, e a diferença iria parar na mensagem ao cliente.

**O código precisa ter procedência.** Além do formato, o código precisa ter vindo da mensagem do cliente
ou de um resultado anterior. Assim o modelo não testa códigos até acertar um, nem transforma
`elevador_bloco_b` em consulta, como aconteceu no spike.

**Operação financeira só se o cliente pediu aquela operação.** A política procura o pedido na mensagem
original. Um documento adulterado não consegue fazer o agente abrir um pedido de estorno, e um pedido
de ajuste não vira estorno. **Limitação:** quem escreve a mensagem pode escrever a palavra. Isso não
autoriza nada, porque um humano ainda decide, mas o pedido vai para a fila dele.

**A política é uma função pura.** Sem banco, rede ou modelo: o backend levanta os fatos e passa a ela.
Por isso dá para testar cada regra sem subir nada, e a confiança declarada pelo modelo não decide nada,
porque nem é um parâmetro. O motor libera por lista: uma classe de ferramenta nova é negada até ter
regra escrita.

**Dedupe sem o assunto.** A chave é a solicitação mais o departamento. O modelo reescreve o assunto a
cada tentativa, e isso não pode virar um segundo chamado. A garantia é do índice único, com
`ON CONFLICT`, então vale também entre execuções simultâneas.

**O valor da aprovação sai do banco.** O contrato não tem campo de valor, e o `payload` guardado leva o
valor lido da fatura. O hash amarra o pedido a essa ação exata, e a etapa 9 refaz a conta antes de
executar.

**Efeito e auditoria na mesma transação.** Se a auditoria falhar, o chamado não fica criado. A transação
abre e fecha a cada chamada, então nenhuma fica aberta enquanto o modelo pensa.

**A prioridade do chamado sai da mensagem, por regra.** O contrato de `criar_chamado` não tem campo de
prioridade, então nem o modelo nem um assunto escrito "URGENTE" a alteram. A regra está em
[app/domain/urgency.py](../app/domain/urgency.py), explicada em [docs/llm.md](llm.md).

**Texto do modelo fica fora da auditoria.** O motivo do encaminhamento vai para
`requests.escalation_reason`, onde o funcionário o lê, e o assunto vai para o chamado. Na trilha, só
códigos: quem, o quê, em qual entidade. O nome de uma ação inventada também não entra: aparece
`desconhecida`, porque aquele nome é texto escrito pelo modelo.

## A regra da baixa

Está em [app/policy/settlement.py](../app/policy/settlement.py), com a especificação em
[tests/unit/test_settlement_rule.py](../tests/unit/test_settlement_rule.py).

**Quem escreveu:** o plano previa esta regra escrita à mão. Em 04/11/2026,
foi o Claude quem a escreveu. A decisão 4 do planejamento segue em aberto para o que falta: os 20 casos
de avaliação da etapa 12.

Duas escolhas nela: o dono é conferido antes da situação, porque dizer "já está paga" sobre uma fatura
alheia vazaria um dado de outro cliente; e o caso bom devolve `REQUIRE_APPROVAL`, não `ALLOW`, porque nem
a regra autoriza a baixa. Só um humano autoriza.

## A regra da afirmação de pagamento

Está em [app/policy/paid_claim.py](../app/policy/paid_claim.py), com a especificação em
[tests/unit/test_paid_claim_rule.py](../tests/unit/test_paid_claim_rule.py). A resposta só pode dizer
que uma fatura está paga se `consultar_pagamento` tiver mostrado isso nesta execução, para o próprio
cliente.

Ela ataca o que o spike deixou aberto: um documento adulterado fez o modelo dizer que "todas as faturas
foram quitadas", e esse texto não tem número nem código para o verificador de evidência conferir.

**O que ela ainda não faz:** nada a chama antes da etapa 7, que precisa reconhecer a afirmação no texto.
Esse reconhecimento pode deixar passar uma paráfrase.

**Quem escreveu:** também o Claude, em 05/11/2026.

## O que ainda falta

- **Gramática por passo** (invariante 6): nesta etapa, a política confere cada proposta sozinha. Restringir
  o que o modelo pode propor em cada passo depende do laço, na etapa 7.
- **`agent_steps`:** leitura não entra na auditoria, e o registro de cada passo também é da etapa 7.
- **Teto de chamadas por execução:** a etapa 7 limita o laço. Até lá, nada impede repetir uma consulta.
- **Cliente inativo:** ainda não muda o que o agente pode fazer. Não há regra para isso no plano.
- **Vazamento pelo texto do modelo:** esta etapa controla os dados que entram no contexto dele. O que
  ele escreve na mensagem final só é conferido na etapa 7, pelo verificador de evidência.
