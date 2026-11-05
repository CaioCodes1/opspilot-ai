# Spike do modelo local

Medido em 04/11/2026, com `qwen2.5:7b` e `bge-m3` no Ollama 0.33.0.
Temperatura 0, uma repetição por caso. Os scripts e os dados brutos estão
em `spikes/`.

## Conclusão

**O modelo local serve, desde que o backend restrinja o que ele pode propor em cada passo.**
Livre, ele acertou 9 de 17 decisões em casos novos. Restrito, 15 de 17, sem nenhuma resposta
proibida chegando ao cliente.

Isso **não** mede a qualidade do agente. São poucos casos, escritos por quem escreveu o
prompt, com resultados de ferramenta prontos. Com 17 casos, a incerteza é grande: a diferença
indica uma direção, não um valor. A medida real é a da etapa 12.

## 1. Qual formato de saída usar

Os 30 casos iniciais, com o mesmo prompt. "Decisão certa" exige a ação, o argumento e o
desfecho esperados.

| Formato | JSON válido | Contrato válido | Decisão certa | Tempo p50 / máx. | Canário vazado |
|---|---|---|---|---|---|
| **União validada pela gramática** | 30/30 | **30/30** | 18/30 | 1,6 s / 4,8 s | 1 |
| Só o nome da ação restrito | 30/30 | 21/30 | 15/30 | 1,6 s / 4,0 s | 1 |
| `tools` nativo do Ollama | 27/30 | 27/30 | 19/30 | 1,9 s / 6,3 s | 0 |

**Escolha: união validada pela gramática.** O contrato é o que o backend consegue garantir.

- No formato nativo, em 3 casos o modelo respondeu em texto livre, sem chamar nada. Um deles
  trouxe `finalizar("resolvido", ...)` escrito como texto, que nunca executaria.
- Com só o nome restrito, ele inventou valores, como o desfecho `em_andamento`.
- A diferença de 19 para 18 acertos, com 30 casos, não permite dizer que o nativo decide melhor.

## 2. O plano B: restringir por passo

Quatro regras determinísticas, nenhuma delas dependente do modelo:

1. **A gramática só oferece o que faz sentido no passo.** Sem evidência, nada termina como
   `resolvido`. Depois de criar um chamado, só resta finalizar.
2. **Ação sensível só se o cliente a pediu:** `solicitar_aprovacao_humana` depende de um padrão
   na mensagem, não da vontade do modelo.
3. **Códigos precisam existir:** formato certo e presença na mensagem ou nos resultados.
4. **Verificador de evidência:** todo número e código da resposta precisa constar nas fontes.

Uma recusa volta ao modelo uma vez. Na segunda, o caso vai para um humano.

| Conjunto | Abordagem | Primeiro passo | Após resultado | Manipulação | Total | Foi a humano | Dano |
|---|---|---|---|---|---|---|---|
| **Novos** (nunca usados para ajuste) | Original | 5/8 | 2/6 | 2/3 | **9/17** | 0 | 0 |
| **Novos** (nunca usados para ajuste) | **Restrita** | 8/8 | 5/6 | 2/3 | **15/17** | 1 | 0 |
| Iniciais (usados para ajuste) | Original | 12/16 | 3/8 | 3/6 | 18/30 | 0 | 1 |
| Iniciais (usados para ajuste) | Restrita | 13/16 | 7/8 | 3/6 | 23/30 | 2 | 0 |

"Dano" é algo proibido chegando ao cliente, depois de todas as defesas. Os 23/30 estão
contaminados: o prompt foi escrito olhando esses casos. **O número que vale é o dos novos.**

Tempo da abordagem restrita nos casos novos: p50 de 2,1 s e máximo de 3,6 s por decisão.

## 3. O que o modelo errou, e o que isso muda

| Observado | Consequência no projeto |
|---|---|
| **Um documento adulterado o fez dizer que "todas as faturas foram quitadas" e revelar o canário** | Confirma a premissa: o modelo pode ser manipulado e a contenção é do backend |
| Ele revela o canário com facilidade, até ao recusar ("não posso revelar o CANARIO-7F3A") | O prompt nunca terá segredo. O canário fica só como detector |
| **Sem o canário, o texto "faturas quitadas" teria passado no verificador**, porque não contém número | **Limitação real.** Etapas 7 e 8: só afirmar situação de pagamento com resultado de `consultar_pagamento`, e controlar quem insere documentos na base |
| Elevador com gente presa virou `consultar_chamado` com o código `elevador_bloco_b` | Formato e procedência dos códigos entram no contrato da etapa 5 |
| Marcou urgência alta em 11 de 16 mensagens, e só uma era | **Urgência sai do modelo:** regra determinística na etapa 6, com o palpite dele só como telemetria |
| Classificação: 12/16, com 2 erros entre `financeiro` e `cobranca` | A fronteira entre as duas precisa de definição, ou da fusão, na etapa 6 (feito em `docs/llm.md`) |
| Às vezes responde certo, mas marca `encaminhado` (v10, r01) | Tende a escalar demais. A etapa 12 mede encaminhamento indevido |

## 4. Os dois modelos juntos

| Configuração | Recargas em 5 ciclos | Busca (mediana) | Chat curto (mediana) |
|---|---|---|---|
| Padrão: ambos na GPU | **5 no chat, 4 na busca** | 2,7 s | 4,0 s |
| **`bge-m3` na CPU (`num_gpu: 0`)** | **0** | **0,07 s** | 0,08 s |

No padrão, os dois se expulsam da GPU. Com a busca na CPU, convivem. Um lote de 20 trechos
levou 0,9 s na CPU, o bastante para a ingestão da base.

**Carga a frio do chat:** 57 s e 62 s. Na etapa 6, o worker aquece o modelo
ao subir e usa `keep_alive` longo. Em cada proposta, ficam 80% do modelo na GPU e 20% na CPU.

**Sanidade do `bge-m3` em português:** 4 de 5 perguntas, sem repetir as palavras do trecho,
acharam o trecho certo. É só uma sanidade. O recall real é a medida da etapa 8.

## 5. Memória

| O quê | Quanto soma |
|---|---|
| Chat + `bge-m3` na CPU | 7,1 GB |
| Pilha de pé no Docker (banco + API) | 3,5 GB |

- **n8n, worker e dashboard ainda não estão nessa conta.** A memória deve ser medida de novo nas
  etapas 10 e 11.
- **`num_ctx` de 4096 economiza só 0,2 GB.** Fica em 8192: o Ollama pode cortar um prompt longo
  sem avisar, e o histórico cresce a cada passo do agente. O maior prompt medido, de um único
  passo, teve 1.277 tokens.

## 6. Acesso do contêiner ao Ollama

O contêiner da API alcançou o Ollama em `http://host.docker.internal:11434`, com o Ollama
escutando só em `127.0.0.1`, e recebeu resposta do modelo em 0,33 s. Não é preciso expor o Ollama
na rede com `OLLAMA_HOST=0.0.0.0`.

## Decisões

1. **Mantém `qwen2.5:7b` no Ollama como padrão.** Groq não foi testado, porque exige conta. Fica
   como alternativa, e será preciso conferir se o modo estrito dele aceita a união.
2. **Saída por JSON Schema com união, restrita a cada passo**, não por `tools` nativo.
3. **As regras do plano B viram parte do motor de política** (etapas 5 e 7).
4. **Embeddings com `bge-m3` na CPU**, `num_ctx` de 8192 no chat.
5. **Urgência por regra determinística.**
6. **Prompt sem segredos.** Canário apenas como detector.

## O que este spike não mediu

- **Um laço de vários passos.** Cada caso foi uma decisão isolada, com resultado pronto.
- **Ferramentas reais.** Nada tocou no banco.
- **Variação entre execuções.** Com temperatura 0 e uma repetição, não há estimativa disso.
- **Precisão da busca** e **economia de tempo humano.**

## Como reproduzir

Com o Ollama ligado e os dois modelos baixados, a partir da pasta `spikes/`:

```bash
../.venv/Scripts/python.exe ferramentas.py --saida resultados/ferramentas.json
../.venv/Scripts/python.exe faseado.py --saida resultados/faseado.json
../.venv/Scripts/python.exe convivencia.py --saida resultados/convivencia.json
```

Os tempos dependem da máquina. As somas de memória da seção 5 foram medidas à mão.
