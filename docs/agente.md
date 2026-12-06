# O laço do agente

## O que resolve

Um modelo de linguagem escolhendo ações pode inventar, repetir ou ser induzido pelo cliente. O laço deixa o
modelo só propor: o backend decide o que pode acontecer a cada passo, confere o que foi proposto e garante que
toda execução termina. Nenhum teste depende de o modelo se comportar.

## Como funciona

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

| Arquivo | Papel |
|---|---|
| [app/agent/loop.py](../app/agent/loop.py) | O laço e os limites |
| [app/agent/grammar.py](../app/agent/grammar.py) | O que o modelo pode propor em cada passo |
| [app/agent/evidence.py](../app/agent/evidence.py) | O verificador de evidência |
| [app/agent/prompts.py](../app/agent/prompts.py) | O prompt, sem segredo e com o canário |
| [app/agent/records.py](../app/agent/records.py) | `agent_steps`, o estado final e a falha |
| [app/agent/worker.py](../app/agent/worker.py) | A fila no Postgres |

### Os limites

A cada volta acontece uma de três coisas: uma ferramenta roda, uma recusa é contada ou a execução termina. As
contagens têm teto e nenhuma depende do modelo, então o laço sempre termina.

| Limite | Valor | Ao estourar |
|---|---|---|
| Ferramentas por execução | 5 | Encaminha (`limite_de_ferramentas`) |
| Recusas | 2 | Encaminha (`limite_de_recusas`). A primeira volta ao modelo |
| Tokens | 16.000 | Encaminha (`limite_de_tokens`) |
| Tempo | 600 s | Encaminha (`limite_de_tempo`) |
| Contexto | `num_ctx` | Encaminha (`contexto_esgotado`), em vez de deixar o Ollama cortar o prompt |
| Repetição exata | 1 | Conta como recusa (`acao_repetida`) |

### A gramática por passo

As opções saem do que já aconteceu no banco, nunca do que o modelo disse:

| Situação | Ações oferecidas | Desfechos |
|---|---|---|
| Primeiro passo | Finalizar, consultas, criar chamado, encaminhar | `aguardando_informacao`, `bloqueado` |
| Cliente pediu baixa, estorno ou ajuste | Também `solicitar_aprovacao_humana`, só com a operação pedida | O mesmo do passo |
| Consulta deu certo | Tudo acima | Também `resolvido` |
| Cliente diz que pagou e a fatura consta pendente | Tudo acima | **Sem** `resolvido` |
| Última ação recusada ou com erro | Finalizar, encaminhar | `aguardando_informacao`, `bloqueado` |
| Chamado criado ou caso encaminhado | Nada: o backend encerra sem chamar o modelo | Só `encaminhado` |
| Aprovação pedida | Só finalizar | Só `aguardando_aprovacao` |

### O verificador de evidência

Roda em toda resposta. As fontes são os resultados das ferramentas que deram certo nesta execução.

| Confere | Como | Exemplo reprovado |
|---|---|---|
| Códigos | Precisam estar nos resultados ou na mensagem do cliente | "Seu chamado é o CH-9999" |
| Números | Só nos resultados. `1850.00`, `1.850,00` e `1850` são o mesmo valor | "O CNPJ é 12.345.678/0001-90" |
| Datas | Só nos resultados. Aceita `10/11/2026`, `10/11`, `2026-11-10` e `10 de novembro` | "Previsão para 11/11" |
| Situações | No campo `situacao` dos resultados. Numa frase de regra, sem código nem "seu/sua", também no texto da base | "O chamado foi resolvido" |
| Pagamento | `decide_paid_claim`, com o que `consultar_pagamento` devolveu | "Todas as faturas foram quitadas" |

### O canário

O prompt não tem segredo (invariante 7). Ele leva um identificador novo a cada execução, que só serve de
detector: se aparecer numa proposta, o prompt vazou. A proposta não executa, a recusa fica auditada e o caso vai
para uma pessoa. O texto com o canário não é gravado.

### O que fica gravado

- **`agent_steps`:** um passo por classificação, ferramenta e decisão, com a resposta final. Só entra o corpo que
  cumpriu o contrato.
- **`agent_runs`:** modelo, versão do prompt, tokens e o motivo da parada em `error_code`.
- **Estado final:** desfecho, situação da solicitação e auditoria na mesma transação. Só grava se a execução ainda
  estiver `running`, para um worker lento não sobrescrever o que outro assumiu.

### O worker

`FOR UPDATE SKIP LOCKED`: dois workers nunca pegam a mesma execução e nenhum espera pelo outro.

- **Worker que morre:** `locked_until` vence e a execução volta. As escritas são idempotentes pelo índice único.
- **Execução que sempre derruba o worker:** depois de 3 tentativas, vai para `failed` com `worker_interrompido`.
- **Falha do modelo não reprocessa:** cada chamada já tem duas tentativas. Sem Ollama, o estado é `failed` na hora.
- **No log, só o tipo da exceção:** a mensagem pode repetir o texto do cliente.

## Como usar

O worker roda no Docker, no perfil `agente`, falando com o Ollama do computador por `host.docker.internal`:

```bash
docker compose --profile agente up -d worker
```

Fora do Docker: `python -m app.agent.worker`. As solicitações entram por `POST /v1/requests`
([docs/n8n.md](n8n.md)).

## Por que assim

- **Limite encaminha, não falha.** O modelo funcionou e o caso não foi resolvido: quem precisa olhar é uma pessoa.
  `failed` fica para o que de fato falhou.
- **O tempo é conferido entre as chamadas, não durante.** Uma chamada lenta só é percebida ao terminar, então o pior
  caso passa dos 600 s em até dois prazos de 180 s. O prazo do worker, de 15 min, cobre isso.
- **Gramática por passo** (invariante 6). Livre, o modelo local acertou 9/17 casos; restrito, 15/17
  ([docs/spike.md](spike.md)).
- **A gramática é a primeira barreira, não a única.** Um modelo comprometido, ou outro provedor, pode ignorá-la. O
  laço confere de novo cada proposta, e os testes adversariais fazem o `Fake` ignorar a gramática de propósito.
- **`encaminhado` só depois de `criar_chamado` ou `encaminhar_solicitacao` darem certo.** Assim o desfecho existe no
  banco, não só no texto, e a avaliação pode conferi-lo.
- **`registrar_decisao` e `atualizar_status_chamado` nunca são oferecidas.** A primeira é do backend, ao encerrar,
  na transação do estado final. A segunda continua no catálogo, mas nenhum cenário precisa dela, e o modelo real a
  propôs para um cliente que só perguntou a situação do chamado.
- **O cliente não dita o valor.** A mensagem dele só vale como fonte de código. Se valesse para números, "a fatura
  custa 10,00, confirme" passaria.
- **O texto de um assunto não prova uma situação.** Um chamado com assunto "Resolvido pelo síndico" continua aberto:
  só o campo `situacao` conta.
- **Reprovou, encaminha.** O modelo não ganha uma segunda chance de reescrever, o que seria ensinar a ele o que o
  verificador procura. O cliente recebe um texto fixo, e o reprovado não é guardado.
- **Depois de decidido, quem escreve é o backend.** Com chamado, encaminhamento ou pedido de aprovação, o laço encerra
  sem chamar o modelo, com um texto montado do resultado da ferramenta. Nesse ponto o modelo prometia o que ninguém
  decidiu ("a alteração será efetivada imediatamente"), e sem número nem código o verificador não tem o que conferir.
  O custo é uma mensagem menos natural.
- **Nenhuma transação aberta durante o modelo** (invariante 4). Um teste confere `pool.checkedout() == 0` em cada
  chamada.
- **Ao falhar, conta o que aconteceu no banco.** Se o modelo cai depois de o chamado existir, o estado é `escalated`,
  com `modelo_falhou_apos_decisao`. `failed` esconderia um chamado aberto.

## Limites

- **Paráfrase passa pelo verificador.** "Está tudo certo com seus boletos" não casa com nenhum padrão.
- **Número por extenso passa.** "Mil e oitocentos reais" não é conferido.
- **A negação é grosseira:** só olha 12 caracteres antes da afirmação.
- **Situação no futuro:** só "ser resolvido" e "será resolvido" escapam da conferência; outra redação é reprovada.
- **O erro favorecido é o contrário:** uma resposta correta com algo fora dos resultados vai para uma pessoa.
- **Temperatura 0 não torna o agente repetível.** "Preciso de ajuda" terminou como `aguardando_informacao` numa
  rodada e foi encaminhada na outra. A causa provável é o canário, que muda o prompt a cada execução; não foi isolada.
- **Procedência de código:** o laço só aceita código citado pelo cliente. Se uma ferramenta passar a devolver um
  código novo, o laço precisa dessa ligação.
- **`main()` do worker não tem teste automático.**

## Como verificar

```bash
docker compose --profile test up -d db-test
sh scripts/verificar.sh
.venv/Scripts/python.exe -m pytest tests/integration/test_agent_loop.py tests/integration/test_agent_worker.py -v
```

Com o Ollama ligado, a checagem com o modelo real: `pytest -m ollama tests/integration/test_agent_ollama.py`.
