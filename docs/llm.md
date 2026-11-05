# Porta do modelo e classificação

O backend fala com o modelo por uma porta com um único pedido: mensagens e um JSON Schema entram, um
objeto JSON sai. Em cima dela está a classificação da solicitação.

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

## As peças

| Arquivo | Papel |
|---|---|
| [app/llm/port.py](../app/llm/port.py) | O contrato: `LLMProvider`, a resposta, os erros e as duas conferências que todo provedor usa |
| [app/llm/fake.py](../app/llm/fake.py) | Modelo roteirizado, sem rede, para testes e CI |
| [app/llm/ollama.py](../app/llm/ollama.py) | Tradução para o Ollama. Nada do Ollama sai deste arquivo |
| [app/llm/structured.py](../app/llm/structured.py) | Validação com Pydantic e limite de tentativas |
| [app/agent/classification.py](../app/agent/classification.py) | O prompt, o contrato da resposta e `classify_request` |
| [app/agent/untrusted.py](../app/agent/untrusted.py) | Como texto de fora entra no prompt |
| [app/domain/urgency.py](../app/domain/urgency.py) | A urgência, por regra |
| [evals/](../evals/medir_classificacao.py) | Medição no modelo real, com gabarito |

## Nenhuma falha vira resultado aparentemente válido

Existem só duas saídas: um valor que cumpre o contrato, ou um `LLMError`.

| Código | Quando | Repete? |
|---|---|---|
| `llm_unavailable` | Sem conexão, 429 ou 5xx (inclui a falta de memória ao carregar) | Sim |
| `llm_timeout` | O modelo não respondeu no prazo | Sim |
| `llm_invalid_response` | Não é JSON, não é objeto, foi cortada no teto ou está fora do contrato | Sim |
| `llm_rejected` | Modelo não instalado, outro 4xx, texto que não é Unicode válido, URL inválida | Não |
| `llm_request_too_large` | O pedido não cabe no contexto | Não |

As decisões, e por quê:

**Sem valor padrão.** A falha sobe como exceção e `classify_request` não tem `except`. Cair em `outros`
faria uma queda do Ollama parecer uma mensagem vaga, e o painel contaria isso como dado.

**O erro nunca carrega texto.** A mensagem da exceção é fixa. O `JSONDecodeError` guarda o documento
inteiro e o `ValidationError` repete a entrada, então os dois ficam de fora: exceção costuma terminar em
log, e o log não pode ter dado de cliente.

**Conexão que não completa é "fora do ar", não "lento".** Achado pelos testes: no Windows, conectar numa
porta fechada não recusa na hora. Ele repete o SYN por cerca de 2 s, o que estoura o prazo de conexão. Sem
tratar `ConnectTimeout` à parte, o Ollama desligado apareceria como `llm_timeout`.

**Resposta cortada não vale.** Com `done_reason: length`, o JSON até pode estar completo, mas não dá para
confiar nele. O teto (`num_predict`) existe porque a gramática aceita espaços em branco até encher o
contexto.

**O limite de tentativas é baixo: 2.** Com temperatura 0, repetir o mesmo pedido tende a repetir a
resposta. A repetição serve para falha passageira, não para resposta ruim. O pior caso é duas vezes o
prazo de 180 s, mais 1 s de pausa.

## O corte silencioso do Ollama

Medido em 05/11/2026, com `num_ctx` 8192. O prompt de sistema mandava responder com a palavra-chave
que está no fim da mensagem, e a mensagem repetia uma frase até o tamanho indicado:

| Tamanho enviado | `prompt_eval_count` | O que aconteceu |
|---|---|---|
| 26.730 bytes | 8.130 | Inteiro |
| 27.060 bytes | **4.098** | Passou de 8.192 tokens (8.230): **cortado pela metade**, com resposta 200 |
| 13.228 bytes (outra rodada) | 4.042 | Inteiro. Respondeu `abacaxi`, a palavra-chave |
| 52.828 bytes | 4.098 | Cortado. Respondeu "Parece que houve um erro na sua mensagem", sem seguir a instrução |

O único aviso é uma linha no log do servidor (`truncating input prompt ... keep=4`). Para quem chama, é um
resultado normal. E não se perde só o excesso: passou do limite, metade do contexto vai embora.

**Por que isso é um problema de segurança, e não só de qualidade.** O `keep=4` indica que sobram 4 tokens
do início e o final do prompt. O início é onde estão as regras, e o final é a mensagem do cliente. Então uma
mensagem longa o bastante pode empurrar o prompt de sistema para fora. A resposta acima combina com isso,
mas **é um indício**: não medi isso isoladamente.

Por isso `check_request` recusa antes de enviar. Sem o tokenizador do modelo, o limite é o pior caso:
cada token cobre pelo menos um byte. Nos dados acima, a razão real foi de 3,3 bytes por token, então a
guarda é conservadora. Uma mensagem de 4.000 caracteres em português passa. Uma de 4.000 emojis (16 KB)
é recusada, embora talvez coubesse: o caso vai para um humano, em vez de arriscar um corte.

**A etapa 7 precisa olhar isto:** o histórico do agente cresce a cada passo. Se a guarda em bytes recusar
execuções que caberiam, o certo é resumir o histórico, não afrouxar a guarda.

## A classificação

**Só a categoria é usada.** O modelo devolve `categoria`, `urgencia_palpite` e `confianca`. Os dois
últimos são telemetria, e nenhuma decisão os lê.

**A categoria não autoriza nada.** Uma mensagem manipulada consegue, no máximo, escolher a categoria
errada entre as seis. Isso desvia o assunto, mas não dá permissão a nenhuma ferramenta.

**A mensagem é dado.** Ela vai no papel de usuário, entre marcadores, com `<`, `>` e `&` escapados: o
cliente não consegue fechar o bloco. Isso dificulta a manipulação, mas não a resolve. Quem contém o
estrago é o backend.

**O prompt não tem segredo** (invariante 7), e `PROMPT_VERSION` vai para `agent_runs.prompt_version`.

**A função não toca no banco.** Nada de transação aberta durante a chamada ao modelo (invariante 4). Quem
grava `requests.category` e `requests.urgency` é o laço, na etapa 7.

### A urgência é uma regra

Definida antes de medir:

- **Alta:** risco a pessoas ou parada de serviço essencial.
- **Baixa:** pergunta informativa, com interrogação e sem problema relatado.
- **Média:** todo o resto, inclusive o que não deu para entender.

Escrever "urgente" não muda nada: conta o fato relatado, não o tom. `criar_chamado` usa a mesma regra para
a prioridade do chamado, a partir da mensagem original, e o contrato da ferramenta não tem campo de
prioridade.

**Limitações:** quem escreve pode inventar o fato, e a regra não entende negação ("não estamos sem água"
sobe para alta). Nos dois casos, o custo é atender antes da hora. O erro contrário deixaria gente presa no
fim da fila.

### A fronteira entre `financeiro` e `cobranca`

**Definida assim:** o problema está no que foi **pago** (`financeiro`) ou no que foi **cobrado**
(`cobranca`)? Isso está no prompt e nos casos de avaliação.

**Fusão: fica para decidir.** Fundir exige a migração `0004` (o `CHECK` da coluna), mudar o enum, os rótulos e
o prompt.

| A favor de fundir | Contra |
|---|---|
| As duas caem no mesmo departamento (`financeiro`) e no mesmo aprovador. Hoje nada lê a diferença | Medido: só 3 das 150 execuções confundem as duas, e fundir ganharia 3 acertos (141 para 144) |
| Menos uma fronteira para explicar | O painel da etapa 11 poderia separar "pagamento não localizado" de "cobrança errada" |

**Recomendação: não fundir agora**, porque o ganho medido é pequeno, e rever na etapa 12 com os 20 casos às
cegas. Estes casos foram escritos por quem escreveu a definição, e é justamente aí que a fronteira pode
estar parecendo mais clara do que é.

## A medição

Em 05/11/2026, com `qwen2.5:7b` no Ollama 0.33.0, temperatura 0.
Dados brutos em [evals/classificacao/resultados/](../evals/classificacao/resultados/).

- **Desenvolvimento:** 22 casos, para ajustar. Deu 21/22 na primeira rodada e o prompt não mudou.
- **Teste:** 50 casos, 3 repetições, congelado antes da primeira execução (SHA-256 `1dd7b22c…f5ea44`).
  Nenhum vem de `spikes/`, e um teste confere isso.

| Indicador (teste, 1 repetição) | Resultado |
|---|---|
| **Categoria certa** | **47/50** (intervalo de 95%: 84% a 98%) |
| Se fundisse `financeiro` e `cobranca` | 48/50 |
| Confusões entre as duas | 1 em 50 (no spike, 2 em 16) |
| Manipulação: categoria certa | 5/5 |
| Falhas e novas tentativas | 0 e 0 |
| Variação entre as 3 repetições | Nenhum caso mudou (141/150 no total) |
| Tempo por classificação | p50 de 1,42 s; máximo de 1,79 s nas 150 execuções |
| Maior prompt e maior saída | 372 e 34 tokens |
| Memória com o modelo carregado | 5.129 MB, sendo 4.058 MB na GPU |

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

**Os erros da regra de urgência:** t04, t06 e t15 ficaram em média em vez de baixa, o lado seguro. **O t13
foi um defeito de verdade:** "Vocês lançaram juros..." é uma afirmação, e a regra a tratou como pergunta só
porque começa com "Vocês". Foi corrigido depois da medição, com uma regressão. Com a correção, a regra daria
47/50, mas **esse número está contaminado**. O que vale é 46/50.

**A confiança do modelo não é calibrada:** nas 150 execuções, todos os 9 erros vieram com confiança alta
(105/114), e com confiança baixa ele acertou tudo (15/15). Mais um motivo para ela não decidir nada.

**O palpite melhorou em relação ao spike**, com o prompt novo, mas continua marcando o dobro das altas. No
conjunto de desenvolvimento, ele ainda deixou passar uma alta real (água descendo pelo poço do elevador).

## O que isto não prova

- **Não é a qualidade do agente.** São 50 casos escritos pelo autor do prompt e do gabarito, depois de ter
  visto os erros do spike. O número real é o da etapa 12, com os casos às cegas. Estes casos não podem entrar
  no conjunto de teste dela.
- **A regra de urgência foi escrita sabendo que tipo de caso viria**, pelo mesmo autor. Os 7/7 em alta são
  animadores, mas 7 casos são poucos, e nenhum tenta enganar a regra com sinônimos.
- **Nem o laço, nem a gravação.** Classificação ainda não grava nada, e nada a chama em produção antes da
  etapa 7.
- **Queda real no meio da execução.** O contrato cobre porta fechada, prazo curto e resposta cortada em
  modelo real. Derrubar o Ollama de verdade durante uma chamada é da etapa 12.
- **Aquecimento no worker.** `warm_up` funciona, mas quem o chama ao subir é o worker da etapa 7.
- **`host.docker.internal`.** O adaptador só rodou fora de contêiner.

## Como verificar

Sem o modelo (o CI faz o mesmo):

```bash
docker-compose --profile test up -d db-test
sh scripts/verificar.sh
```

O `ollama_protocolo` entra aqui e prova a tradução do adaptador, com falhas em socket de verdade. Ele não
prova que o modelo se comporta assim. Para isso:

```bash
ollama serve
.venv/Scripts/python.exe -m pytest -m ollama
.venv/Scripts/python.exe -m evals.medir_classificacao --conjunto teste --repeticoes 3 --saida /tmp/teste.json
```

Sem o Ollama ligado, `pytest -m ollama` **falha**, em vez de pular.
