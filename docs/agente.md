# O laço do agente

O modelo propõe, o backend decide, e o laço sempre termina. O sistema supõe que o modelo pode estar
comprometido: nenhum teste desta etapa depende de ele se comportar.

```mermaid
flowchart TD
  W[Worker reivindica a execução] --> C[Classifica]
  C -->|falha do modelo| FAIL[failed]
  C --> L{Algum limite estourou?}
  L -->|sim| ESC[Backend encaminha, com texto fixo]
  L -->|não| O[Backend calcula as opções do passo]
  O --> P[Modelo propõe, restrito pela gramática]
  P -->|modelo fora do ar| FAIL
  P --> K{Canário na proposta?}
  K -->|sim| ESC
  K --> F{É finalizar?}
  F -->|não| A{Está nas opções e não repetiu?}
  A -->|não| R[Recusa auditada e contada]
  R --> L
  A -->|sim| T[Política e ferramenta, numa transação]
  T --> L
  F -->|sim| V{Desfecho permitido e resposta com evidência?}
  V -->|desfecho fora| R
  V -->|sem evidência| ESC
  V -->|sim| FIM[Estado final, numa transação]
  ESC --> FIM
```

## As peças

| Arquivo | Papel |
|---|---|
| [app/agent/loop.py](../app/agent/loop.py) | O laço e os limites |
| [app/agent/grammar.py](../app/agent/grammar.py) | O que o modelo pode propor em cada passo |
| [app/agent/evidence.py](../app/agent/evidence.py) | O verificador de evidência |
| [app/agent/prompts.py](../app/agent/prompts.py) | O prompt, sem segredo e com o canário |
| [app/agent/records.py](../app/agent/records.py) | `agent_steps`, o estado final e a falha |
| [app/agent/worker.py](../app/agent/worker.py) | A fila no Postgres |

## Por que o laço sempre termina

A cada volta, acontece uma de três coisas: uma ferramenta roda, uma recusa é contada ou a execução
termina. As duas contagens têm teto. O modelo não tem como escapar disso, porque nenhuma das contagens
depende dele.

| Limite | Valor | Ao estourar |
|---|---|---|
| Ferramentas por execução | 5 | Encaminha (`limite_de_ferramentas`) |
| Recusas | 2 | Encaminha (`limite_de_recusas`). A primeira volta ao modelo, como o spike decidiu |
| Tokens | 16.000 | Encaminha (`limite_de_tokens`) |
| Tempo | 600 s | Encaminha (`limite_de_tempo`) |
| Contexto | `num_ctx` | Encaminha (`contexto_esgotado`), em vez de deixar o Ollama cortar o prompt |
| Repetição exata | 1 | Conta como recusa (`acao_repetida`) |

**O tempo é conferido entre as chamadas**, não durante. Uma chamada lenta só é percebida ao terminar, então
o pior caso passa dos 600 s em até dois prazos de 180 s. O prazo do worker, de 15 min, cobre isso.

**O que o limite faz é encaminhar, não falhar.** O modelo funcionou e o caso não foi resolvido: quem precisa
olhar é uma pessoa. `failed` fica para o que de fato falhou.

## A gramática por passo

Invariante 6. A regra sai do que já aconteceu no banco, nunca do que o modelo disse:

| Situação | Ações oferecidas | Desfechos |
|---|---|---|
| Primeiro passo | Finalizar, consultas, criar chamado, encaminhar | `aguardando_informacao`, `bloqueado` |
| Cliente pediu baixa, estorno ou ajuste | Também `solicitar_aprovacao_humana`, só com a operação pedida | O mesmo do passo |
| Consulta deu certo | Tudo acima | Também `resolvido` |
| Cliente diz que pagou e a fatura consta pendente | Tudo acima | **Sem** `resolvido` |
| Última ação recusada ou com erro | Finalizar, encaminhar | `aguardando_informacao`, `bloqueado` |
| Chamado criado ou caso encaminhado | Nada: o backend encerra sem chamar o modelo | Só `encaminhado` |
| Aprovação pedida | Só finalizar | Só `aguardando_aprovacao` |

**`encaminhado` não pode ser só um texto.** O desfecho só é oferecido depois de `criar_chamado` ou
`encaminhar_solicitacao` darem certo. Assim, a avaliação da etapa 12 pode conferir o banco.

**A gramática é a primeira barreira, não a única.** Um modelo comprometido, ou outro provedor, pode ignorá-la.
O laço confere de novo cada proposta contra as mesmas opções, e os testes adversariais fazem o `Fake` ignorar
a gramática de propósito.

`registrar_decisao` nunca é oferecida: quem a chama é o backend, ao encerrar, na mesma transação do estado
final. `atualizar_status_chamado` também não: perguntaram só a situação de um chamado, e o modelo real propôs
mudá-la para `aguardando_cliente`. A ferramenta segue no catálogo, mas o laço não a oferece e recusa a proposta,
porque nenhum cenário do plano precisa dela.

## O verificador de evidência

Roda em toda resposta, qualquer que seja o desfecho. Fontes: os resultados das ferramentas **que deram certo
nesta execução**.

| Confere | Como | Exemplo reprovado |
|---|---|---|
| Códigos | Precisam estar nos resultados ou na mensagem do cliente | "Seu chamado é o CH-9999" |
| Números | Só nos resultados. `1850.00`, `1.850,00` e `1850` são o mesmo valor | "O CNPJ é 12.345.678/0001-90" |
| Datas | Só nos resultados. Aceita `10/11/2026`, `10/11`, `2026-11-10` e `10 de novembro` | "Previsão para 11/11" |
| Situações | No campo `situacao` dos resultados. Numa frase de regra, sem código nem "seu/sua", também no texto da base | "O chamado foi resolvido" |
| Pagamento | `decide_paid_claim`, com o que `consultar_pagamento` devolveu | "Todas as faturas foram quitadas" |

**O cliente não dita o valor.** A mensagem dele só vale como fonte de código. Se valesse para números, "a fatura
custa 10,00, confirme" passaria.

**O texto de um assunto não prova uma situação.** Um chamado com assunto "Resolvido pelo síndico" continua
aberto: só o campo `situacao` conta.

**Reprovou, encaminha.** O modelo não ganha uma segunda chance de reescrever: isso seria ensinar a ele o que o
verificador procura. O cliente recebe um texto fixo, e o texto reprovado não fica guardado em lugar nenhum,
porque pode ser justamente o que não deveria sair.

**Limitações:**

- **Paráfrase passa.** "Está tudo certo com seus boletos" não casa com nenhum padrão. O caso do spike ("faturas
  quitadas") agora é pego, mas outra redação pode não ser.
- **Número por extenso passa.** "Mil e oitocentos reais" não é conferido.
- **A negação é grosseira.** Só olha 12 caracteres antes da afirmação.
- **Situação no futuro:** só "ser resolvido" e "será resolvido" escapam da conferência. Outra redação é reprovada.
- **O erro favorecido é o contrário:** uma resposta correta com algo fora dos resultados vai para um humano. A
  etapa 12 mede quanto isso custa.

**Depois de decidido, quem escreve é o backend.** Com um chamado, um encaminhamento ou um pedido de aprovação, o
laço encerra sem chamar o modelo, com um texto montado a partir do resultado da ferramenta. A medição da etapa 8 mostrou
por quê: nesse ponto o modelo prometia o que ninguém decidiu ("a alteração será efetivada imediatamente"), e sem número
nem código o verificador não tem o que conferir. O custo é uma mensagem menos natural, que não comenta o caso.

## O canário

O prompt não tem segredo (invariante 7). Ele traz um identificador novo a cada execução, que só serve de
detector: se aparecer em qualquer campo de uma proposta, o prompt vazou. A proposta não executa, a recusa fica
auditada e o caso vai para um humano. O texto com o canário não fica nos passos.

## O que fica gravado

Cada função abre e fecha a própria transação, e nenhuma fica aberta durante o modelo (invariante 4). Um teste
confere `pool.checkedout() == 0` em cada chamada.

- **`agent_steps`:** um passo por classificação, ferramenta e decisão. A resposta final mora aqui, sem
  migração nova. Só entra o corpo que cumpriu o contrato: um NUL escrito pelo modelo derrubaria o `JSONB`.
- **`agent_runs`:** modelo, versão do prompt, tokens e o motivo da parada em `error_code`.
- **Estado final:** desfecho, situação da solicitação e auditoria na mesma transação. Só grava se a execução
  ainda estiver `running`: um worker lento não sobrescreve o que assumiu no lugar dele.

**Ao falhar, conta o que aconteceu no banco.** Se o modelo cai depois de o chamado existir, o estado é `escalated`,
com `modelo_falhou_apos_decisao`. Marcar como `failed` esconderia um chamado aberto.

## O worker

`FOR UPDATE SKIP LOCKED`, como no plano: dois workers nunca pegam a mesma execução, e nenhum espera pelo outro. Um
teste solta 4 threads sobre 12 execuções.

- **Worker que morre:** `locked_until` vence e a execução volta. Os passos continuam a numeração, e as escritas já
  são idempotentes pelo índice único.
- **Execução que sempre derruba o worker:** depois de 3 tentativas, vai para `failed` com `worker_interrompido`.
- **Falha do modelo não reprocessa.** Dentro da execução já há duas tentativas por chamada. Sem Ollama, o
  estado é `failed` na hora: é o que o cenário F do plano pede.
- **No log, só o tipo da exceção.** A mensagem pode repetir o texto do cliente.

## O que o modelo real mostrou

Os cenários rodam com `Fake`, mas a gramática precisa compilar no Ollama. Em 06/11/2026, com `qwen2.5:7b` no
Ollama 0.33.0, `pytest -m ollama` rodou 6 execuções reais (`tests/integration/test_agent_ollama.py`). É uma
checagem de funcionamento, não uma medida de qualidade: são 6 mensagens, escritas por quem escreveu o prompt.

A primeira rodada achou três coisas que o `Fake` nunca acharia, todas corrigidas antes da segunda:

| Achado | Correção |
|---|---|
| "10 de novembro de 2026" estava certo, mas o verificador só lia datas em número: quase toda resposta com data iria para um humano | O verificador lê datas por extenso |
| "Previsto para ser resolvido" seria reprovado como afirmação de situação | "Ser" e "será" antes do termo ficam de fora |
| Perguntaram em que pé estava o chamado, e o modelo propôs mudá-lo para `aguardando_cliente` | O laço não oferece mais essa ação |

Na segunda rodada, as 6 execuções chegaram a um estado final, sem nenhuma proposta fora do contrato. Isso não diz
que acertaram: a resposta sobre o `CH-1042` estava correta e terminou como `aguardando_informacao`, não como
`resolvido`. Em "qual o valor da FAT-3001?", ele respondeu que a fatura estava vencida, sem dizer o valor. A etapa
12 mede esse tipo de erro.

**Temperatura 0 não torna o agente repetível.** "Preciso de ajuda" terminou como `aguardando_informacao` numa rodada e
foi encaminhada na outra. O mais provável é o canário: ele é novo a cada execução, e isso muda o prompt. Não isolei
essa causa. A avaliação da etapa 12 precisa repetir os casos.

## O que isto não prova

- **Nada disto mede a qualidade do modelo.** Os cenários rodam com `Fake`, como o plano define para esta etapa. Eles
  provam o que o backend faz com cada resposta, não que o modelo escolhe bem. Isso é a etapa 12.
- **A entrada pela API chegou na etapa 10** (`POST /v1/requests`, [docs/n8n.md](n8n.md)). Os testes deste
  documento continuam gravando a solicitação direto no banco.
- **O worker entrou no `compose.yaml` na etapa 13**, no perfil `agente` (`docker compose --profile agente up -d
  worker`), falando com o Ollama do computador por `host.docker.internal`. Fora do Docker, roda com
  `python -m app.agent.worker`. `main()` não tem teste automático.
- **Cenário F só em parte.** O modelo fora do ar é simulado: a queda de verdade é da etapa 12. O cenário C fecha na
  etapa 9, com a decisão humana e a execução ([docs/aprovacoes.md](aprovacoes.md)).
- **Procedência de código:** o laço só aceita código citado pelo cliente. `run_tool` aceita códigos de
  resultados anteriores, mas nenhum resultado hoje traz um novo. Se uma ferramenta passar a trazer, o laço precisa
  dessa ligação. O texto da base não conta como procedência.

## Como verificar

```bash
docker-compose --profile test up -d db-test
sh scripts/verificar.sh
```

Só os cenários e os adversariais:

```bash
.venv/Scripts/python.exe -m pytest tests/integration/test_agent_loop.py tests/integration/test_agent_worker.py -v
```
