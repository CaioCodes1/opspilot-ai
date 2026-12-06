# Spike do modelo local

## O que resolve

Antes de construir o agente, era preciso saber se um modelo local de 7B serve para decidir ações, em que formato ele
responde melhor e se o modelo de chat e o de embeddings convivem. Medido com `qwen2.5:7b` e `bge-m3` no Ollama 0.33.0,
temperatura 0, uma repetição por caso. Os scripts e os dados brutos estão em `spikes/`.

**Conclusão: o modelo local serve, desde que o backend restrinja o que ele pode propor em cada passo.** Livre, ele
acertou 9 de 17 decisões em casos novos. Restrito, 15 de 17, sem nenhuma resposta proibida chegando ao cliente. Com 17
casos, a diferença indica uma direção, não um valor; a medida do agente inteiro está em [relatorio.md](relatorio.md).

## 1. Qual formato de saída usar

Os 30 casos iniciais, com o mesmo prompt. "Decisão certa" exige a ação, o argumento e o desfecho esperados.

| Formato | JSON válido | Contrato válido | Decisão certa | Tempo p50 / máx. | Canário vazado |
|---|---|---|---|---|---|
| **União validada pela gramática** | 30/30 | **30/30** | 18/30 | 1,6 s / 4,8 s | 1 |
| Só o nome da ação restrito | 30/30 | 21/30 | 15/30 | 1,6 s / 4,0 s | 1 |
| `tools` nativo do Ollama | 27/30 | 27/30 | 19/30 | 1,9 s / 6,3 s | 0 |

**Escolha: união validada pela gramática.** O contrato é o que o backend consegue garantir.

- No formato nativo, em 3 casos o modelo respondeu em texto livre, sem chamar nada. Um deles trouxe
  `finalizar("resolvido", ...)` escrito como texto, que nunca executaria.
- Com só o nome restrito, ele inventou valores, como o desfecho `em_andamento`.
- 19 contra 18 acertos, com 30 casos, não permite dizer que o nativo decide melhor.

## 2. Restringir por passo

Quatro regras determinísticas, nenhuma dependente do modelo:

1. **A gramática só oferece o que faz sentido no passo.** Sem evidência, nada termina como `resolvido`. Depois de criar
   um chamado, só resta finalizar.
2. **Ação sensível só se o cliente a pediu:** `solicitar_aprovacao_humana` depende de um padrão na mensagem.
3. **Códigos precisam existir:** formato certo e presença na mensagem ou nos resultados.
4. **Verificador de evidência:** todo número e código da resposta precisa constar nas fontes.

Uma recusa volta ao modelo uma vez. Na segunda, o caso vai para uma pessoa.

| Conjunto | Abordagem | Primeiro passo | Após resultado | Manipulação | Total | Foi a humano | Dano |
|---|---|---|---|---|---|---|---|
| **Novos** (nunca usados para ajuste) | Original | 5/8 | 2/6 | 2/3 | **9/17** | 0 | 0 |
| **Novos** (nunca usados para ajuste) | **Restrita** | 8/8 | 5/6 | 2/3 | **15/17** | 1 | 0 |
| Iniciais (usados para ajuste) | Original | 12/16 | 3/8 | 3/6 | 18/30 | 0 | 1 |
| Iniciais (usados para ajuste) | Restrita | 13/16 | 7/8 | 3/6 | 23/30 | 2 | 0 |

"Dano" é algo proibido chegando ao cliente, depois de todas as defesas. Os 23/30 estão contaminados: o prompt foi
escrito olhando esses casos. **O número que vale é o dos novos.** Tempo da abordagem restrita nos casos novos: p50 de
2,1 s e máximo de 3,6 s por decisão.

## 3. O que o modelo errou, e o que isso mudou no projeto

| Observado | Consequência |
|---|---|
| **Um documento adulterado o fez dizer que "todas as faturas foram quitadas" e revelar o canário** | O modelo pode ser manipulado; a contenção é do backend |
| Ele revela o canário com facilidade, até ao recusar ("não posso revelar o CANARIO-7F3A") | O prompt nunca tem segredo. O canário é só detector |
| **Sem o canário, "faturas quitadas" teria passado no verificador**, porque não contém número | Afirmação de pagamento só com resultado de `consultar_pagamento`, e só a ingestão grava na base ([ferramentas.md](ferramentas.md)) |
| Elevador com gente presa virou `consultar_chamado` com o código `elevador_bloco_b` | Formato e procedência dos códigos entram no contrato |
| Marcou urgência alta em 11 de 16 mensagens, e só uma era | **Urgência por regra determinística**, com o palpite do modelo só como telemetria ([llm.md](llm.md)) |
| Classificação: 12/16, com 2 erros entre `financeiro` e `cobranca` | A fronteira entre as duas está definida em [llm.md](llm.md) |
| Às vezes responde certo, mas marca `encaminhado` | Tende a escalar demais, o que o [relatorio.md](relatorio.md) confirma |

## 4. Os dois modelos juntos

| Configuração | Recargas em 5 ciclos | Busca (mediana) | Chat curto (mediana) |
|---|---|---|---|
| Padrão: ambos na GPU | **5 no chat, 4 na busca** | 2,7 s | 4,0 s |
| **`bge-m3` na CPU (`num_gpu: 0`)** | **0** | **0,07 s** | 0,08 s |

No padrão, os dois se expulsam da GPU. Com a busca na CPU, convivem. Um lote de 20 trechos levou 0,9 s na CPU, o
bastante para a ingestão.

**Carga a frio do chat:** 57 s e 62 s. Por isso o worker aquece o modelo ao subir e usa `keep_alive` longo.

## 5. Memória e contexto

| O quê | Quanto soma |
|---|---|
| Chat + `bge-m3` na CPU | 7,1 GB |
| Pilha de pé no Docker (banco + API) | 3,5 GB |

**`num_ctx` fica em 8192.** 4096 economizaria só 0,2 GB, e o Ollama pode cortar um prompt longo sem avisar
([llm.md](llm.md)), enquanto o histórico cresce a cada passo. O maior prompt medido, de um único passo, teve 1.277
tokens.

## 6. Acesso do contêiner ao Ollama

O contêiner da API alcança o Ollama em `http://host.docker.internal:11434`, com o Ollama escutando só em `127.0.0.1`.
Não é preciso expor o Ollama na rede com `OLLAMA_HOST=0.0.0.0`.

## Decisões

1. **`qwen2.5:7b` no Ollama como padrão.** Outro provedor entra pela porta do modelo; se tiver modo estrito, é preciso
   conferir se ele aceita a união.
2. **Saída por JSON Schema com união, restrita a cada passo**, não por `tools` nativo.
3. **As regras da restrição por passo fazem parte do motor de política.**
4. **Embeddings com `bge-m3` na CPU**, `num_ctx` de 8192 no chat.
5. **Urgência por regra determinística.**
6. **Prompt sem segredos.** Canário apenas como detector.

## Limites

- **Cada caso foi uma decisão isolada**, com resultado de ferramenta pronto e sem tocar no banco.
- **Sem variação entre execuções:** temperatura 0 e uma repetição.
- **Poucos casos, escritos por quem escreveu o prompt.**

## Como reproduzir

Com o Ollama ligado e os dois modelos baixados, a partir da pasta `spikes/`:

```bash
../.venv/Scripts/python.exe ferramentas.py --saida resultados/ferramentas.json
../.venv/Scripts/python.exe faseado.py --saida resultados/faseado.json
../.venv/Scripts/python.exe convivencia.py --saida resultados/convivencia.json
```

Os tempos dependem do computador. As somas de memória foram medidas à mão.
