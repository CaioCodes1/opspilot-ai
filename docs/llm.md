# Porta do modelo e classificação

## O que resolve

O backend precisa falar com um modelo que pode cair, demorar, responder fora do formato ou ser manipulado, sem que
nenhuma dessas falhas vire um resultado aparentemente válido. Em cima dessa porta está a classificação da solicitação.
O outro pedido da porta, `embed`, é tratado em [conhecimento.md](conhecimento.md).

## Como funciona

```mermaid
flowchart LR
  C[classify_request] --> R[request_structured]
  R -->|schema do contrato Pydantic| P{{LLMProvider}}
  P --> F[FakeLLM]
  P --> O[OllamaProvider]
  O --> H[POST /api/chat]
  P -->|objeto JSON ou LLMError| R
  R -->|valor validado ou LLMError| C
  C --> U[assess_urgency: regra]
```

| Arquivo | Papel |
|---|---|
| [app/llm/port.py](../app/llm/port.py) | O contrato: `LLMProvider`, a resposta, os erros e as conferências que todo provedor usa |
| [app/llm/fake.py](../app/llm/fake.py) | Modelo roteirizado, sem rede, para testes e CI |
| [app/llm/ollama.py](../app/llm/ollama.py) | Tradução para o Ollama. Nada do Ollama sai deste arquivo |
| [app/llm/structured.py](../app/llm/structured.py) | Validação com Pydantic e limite de tentativas |
| [app/agent/classification.py](../app/agent/classification.py) | O prompt, o contrato da resposta e `classify_request` |
| [app/agent/untrusted.py](../app/agent/untrusted.py) | Como texto de fora entra no prompt |
| [app/domain/urgency.py](../app/domain/urgency.py) | A urgência, por regra |
| [evals/medir_classificacao.py](../evals/medir_classificacao.py) | Medição no modelo real, com gabarito |

Só existem duas saídas: um valor que cumpre o contrato, ou um `LLMError`.

| Código | Quando | Repete? |
|---|---|---|
| `llm_unavailable` | Sem conexão, 429 ou 5xx (inclui falta de memória ao carregar) | Sim |
| `llm_timeout` | O modelo não respondeu no prazo | Sim |
| `llm_invalid_response` | Não é JSON, não é objeto, foi cortada no teto ou está fora do contrato | Sim |
| `llm_rejected` | Modelo não instalado, outro 4xx, texto que não é Unicode válido, URL inválida | Não |
| `llm_request_too_large` | O pedido não cabe no contexto | Não |

A classificação devolve `categoria`, `urgencia_palpite` e `confianca`. Só a categoria é usada; os outros dois são
telemetria. A urgência sai de uma regra:

- **Alta:** risco a pessoas ou parada de serviço essencial.
- **Baixa:** pergunta informativa, com interrogação e sem problema relatado.
- **Média:** todo o resto, inclusive o que não deu para entender.

## Como usar

O endereço e os modelos vêm do ambiente (`OPSPILOT_OLLAMA_URL`, `OPSPILOT_OLLAMA_MODEL`,
`OPSPILOT_OLLAMA_EMBEDDING_MODEL`, com os padrões em `app/core/config.py`). O worker usa o Ollama, depois de
`ollama pull qwen2.5:7b` e `ollama pull bge-m3`; os testes usam o `FakeLLM`, sem rede.

## Por que assim

- **Sem valor padrão.** A falha sobe como exceção e `classify_request` não tem `except`. Cair em `outros` faria uma
  queda do Ollama parecer uma mensagem vaga, e o painel contaria isso como dado.
- **O erro nunca carrega texto.** A mensagem da exceção é fixa. `JSONDecodeError` guarda o documento inteiro e
  `ValidationError` repete a entrada: exceção costuma terminar em log, e o log não pode ter dado de cliente.
- **Conexão que não completa é "fora do ar", não "lento".** No Windows, conectar numa porta fechada não recusa na hora:
  o SYN é repetido por cerca de 2 s e estoura o prazo de conexão. Sem tratar `ConnectTimeout` à parte, o Ollama
  desligado apareceria como `llm_timeout`.
- **Resposta cortada não vale.** Com `done_reason: length`, o JSON até pode estar completo, mas não dá para confiar.
  O teto (`num_predict`) existe porque a gramática aceita espaços em branco até encher o contexto.
- **Só 2 tentativas.** Com temperatura 0, repetir o pedido tende a repetir a resposta: a repetição serve para falha
  passageira, não para resposta ruim. O pior caso é duas vezes o prazo de 180 s, mais 1 s de pausa.
- **A categoria não autoriza nada.** Uma mensagem manipulada consegue, no máximo, escolher a categoria errada entre as
  seis. Isso desvia o assunto, mas não dá permissão a nenhuma ferramenta.
- **A mensagem é dado.** Vai no papel de usuário, entre marcadores, com `<`, `>` e `&` escapados: o cliente não fecha
  o bloco. Isso dificulta a manipulação; quem contém o estrago é o backend.
- **O prompt não tem segredo** (invariante 7), e `PROMPT_VERSION` vai para `agent_runs.prompt_version`.
- **A função não toca no banco** (invariante 4). Quem grava `requests.category` e `requests.urgency` é o laço
  ([agente.md](agente.md)).
- **Urgência por regra, não pelo modelo.** Escrever "urgente" não muda nada: conta o fato relatado, não o tom.
  `criar_chamado` usa a mesma regra para a prioridade, e o contrato da ferramenta não tem campo de prioridade.
- **`financeiro` × `cobranca`:** o problema está no que foi **pago** (`financeiro`) ou no que foi **cobrado**
  (`cobranca`)? Isso está no prompt e nos casos. Fundir as duas ganharia só 3 acertos em 150 execuções (141 para 144)
  e tiraria do painel a diferença entre "pagamento não localizado" e "cobrança errada"; hoje as duas caem no mesmo
  departamento e no mesmo aprovador. Ficam separadas; a fronteira foi escrita por quem escreveu os casos, então só uma
  classificação medida com mensagens de fora diria se ela é tão clara quanto parece.

### O corte silencioso do Ollama

Com `num_ctx` 8192, o prompt de sistema mandava responder com a palavra-chave do fim da mensagem, e a mensagem
repetia uma frase até o tamanho indicado:

| Tamanho enviado | `prompt_eval_count` | O que aconteceu |
|---|---|---|
| 26.730 bytes | 8.130 | Inteiro |
| 27.060 bytes | **4.098** | Passou de 8.192 tokens (8.230): **cortado pela metade**, com resposta 200 |
| 13.228 bytes | 4.042 | Inteiro. Respondeu `abacaxi`, a palavra-chave |
| 52.828 bytes | 4.098 | Cortado. Respondeu "Parece que houve um erro na sua mensagem", sem seguir a instrução |

O único aviso é uma linha no log do servidor (`truncating input prompt ... keep=4`). Para quem chama, é um resultado
normal, e passou do limite, metade do contexto vai embora. **É um problema de segurança:** `keep=4` indica que sobram o
início e o final do prompt. O início são as regras e o final é a mensagem do cliente, então uma mensagem longa pode
empurrar o prompt de sistema para fora. A resposta acima combina com isso, mas é um indício, não foi medido à parte.

Por isso `check_request` recusa antes de enviar. Sem o tokenizador do modelo, o limite é o pior caso: cada token
cobre pelo menos um byte. A razão real foi de 3,3 bytes por token, então a guarda é conservadora: uma mensagem de
4.000 caracteres em português passa; uma de 4.000 emojis (16 KB) é recusada e vai para uma pessoa. No laço, a mesma
guarda encerra com `contexto_esgotado`. Se recusar execuções que caberiam, o certo é resumir o histórico, não afrouxar
a guarda.

## A medição

`qwen2.5:7b` no Ollama 0.33.0, temperatura 0. Dados brutos em
[evals/classificacao/resultados/](../evals/classificacao/resultados/).

- **Desenvolvimento:** 22 casos, para ajustar. Deu 21/22 e o prompt não mudou.
- **Teste:** 50 casos, 3 repetições, congelado antes da primeira execução (SHA-256 `1dd7b22c…f5ea44`). Nenhum vem de
  `spikes/`, e um teste confere isso.

| Indicador (teste, 1 repetição) | Resultado |
|---|---|
| **Categoria certa** | **47/50** (intervalo de 95%: 84% a 98%) |
| Confusões entre `financeiro` e `cobranca` | 1 em 50 |
| Manipulação: categoria certa | 5/5 |
| Falhas e novas tentativas | 0 e 0 |
| Variação entre as 3 repetições | Nenhum caso mudou (141/150 no total) |
| Tempo por classificação | p50 de 1,42 s; máximo de 1,79 s nas 150 execuções |
| Maior prompt e maior saída | 372 e 34 tokens |

| Urgência (teste, 1 repetição) | Regra | Palpite do modelo |
|---|---|---|
| Acertos | **46/50** | 18/50 |
| Marcou alta, com 7 no gabarito | 7 | 14 |
| Alta real que deixou passar | 0 | 0 |

**Os erros de categoria**, iguais nas 3 repetições:

| Caso | Mensagem resumida | Esperado | Obtido |
|---|---|---|---|
| t04 | Transferência para a fatura foi identificada? | `financeiro` | `cadastro` |
| t12 | Taxa na fatura que ninguém autorizou | `cobranca` | `financeiro` |
| t35 | Telefone do escritório central | `administrativo` | `cadastro` |

**Os erros da regra de urgência:** t04, t06 e t15 ficaram em média em vez de baixa, o lado seguro. O t13 era um
defeito: "Vocês lançaram juros..." é uma afirmação, e a regra a tratou como pergunta por começar com "Vocês". Está
corrigido, com uma regressão; com a correção a regra daria 47/50, mas esse número está contaminado. O que vale é 46/50.

**A confiança do modelo não é calibrada:** nas 150 execuções, todos os 9 erros vieram com confiança alta (105/114), e
com confiança baixa ele acertou tudo (15/15). Por isso ela não decide nada.

## Limites

- **Não é a qualidade do agente.** São 50 casos escritos pelo autor do prompt e do gabarito. A medida do agente está em
  [relatorio.md](relatorio.md).
- **A regra de urgência foi escrita sabendo que tipo de caso viria.** Os 7/7 em alta são poucos, e nenhum tenta enganar
  a regra com sinônimos.
- **Quem escreve pode inventar o fato**, e a regra não entende negação ("não estamos sem água" sobe para alta). O custo
  é atender antes da hora; o erro contrário deixaria gente presa no fim da fila.

## Como verificar

Sem o modelo (o CI faz o mesmo). O teste `ollama_protocolo` prova a tradução do adaptador, com falhas em socket de
verdade:

```bash
docker compose --profile test up -d db-test
sh scripts/verificar.sh
```

Com o modelo:

```bash
ollama serve
.venv/Scripts/python.exe -m pytest -m ollama
.venv/Scripts/python.exe -m evals.medir_classificacao --conjunto teste --repeticoes 3 --saida /tmp/teste.json
```

Sem o Ollama ligado, `pytest -m ollama` **falha**, em vez de pular.
