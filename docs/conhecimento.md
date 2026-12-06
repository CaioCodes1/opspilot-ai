# A base de conhecimento

## O que resolve

Perguntas sobre regras, prazos e procedimentos são respondidas a partir de documentos, com busca por
similaridade no pgvector. O ponto não é a busca em si, e sim o que acontece **quando a base não tem a resposta**, e
o que um documento pode ou não provar.

## Como funciona

```mermaid
flowchart TD
  ARQ[base_de_conhecimento/*.md] --> CH[Trechos por seção]
  CH --> EMB1[bge-m3, fora de transação]
  EMB1 --> TX[Troca a base inteira, numa transação]
  TX --> PG[(knowledge_chunks)]

  M[Modelo propõe consultar] --> CTR{Contrato sem campo de texto}
  CTR --> EMB2[Vetor da mensagem gravada, fora de transação]
  EMB2 --> Q[Busca: mesmo modelo e similaridade >= 0,50]
  PG --> Q
  Q -->|trechos| G1[Modelo pode terminar como resolvido]
  Q -->|nada| G2[Gramática tira resolvido: encaminha ou pede informação]
  G1 --> V{Verificador de evidência}
```

| Arquivo | Papel |
|---|---|
| [base_de_conhecimento/](../base_de_conhecimento) | 11 documentos fictícios, 63 trechos. É a origem: o banco é derivado deles |
| [app/knowledge/chunking.py](../app/knowledge/chunking.py) | Documento vira trechos. Regra pura |
| [app/knowledge/ingest.py](../app/knowledge/ingest.py) | Calcula os vetores e troca a base |
| [app/knowledge/search.py](../app/knowledge/search.py) | `embed_query` chama o modelo; `search_chunks` lê o banco |
| [app/domain/knowledge.py](../app/domain/knowledge.py) | `TOP_K`, `MIN_SIMILARITY` e os tamanhos |
| [evals/medir_busca.py](../evals/medir_busca.py) | Recall@k e recusa da busca |
| [evals/medir_recusa.py](../evals/medir_recusa.py) | O que o agente inteiro faz com as mesmas perguntas |

O que o texto da base pode provar:

| O que o texto da base contém | O que vale |
|---|---|
| Um número | Evidência para a resposta |
| "Boletos vencidos têm multa" | Pode ser repetido como regra geral |
| "A FAT-1 está vencida", "Sua fatura está vencida" | Reprovado: fala de um caso, e isso exige `consultar_pagamento` |
| "Todas as faturas foram quitadas" | Reprovado sempre: `decide_paid_claim` só aceita `consultar_pagamento` |
| Um código como `FAT-999` | Não é evidência nem procedência |

## Como usar

Carregar ou recarregar a base depois de mudar os arquivos em `base_de_conhecimento/`:

```bash
docker compose run --rm migrate python -m app.knowledge.ingest
```

A ingestão troca a base inteira numa transação. Documento fora do formato (seções com título) é recusado.

## Por que assim

- **O modelo decide se consulta, não o que consulta.** `consultar_base_de_conhecimento` não tem campo de texto: a
  busca é sempre pela mensagem gravada do cliente. O que `evals/medir_busca.py` mede é o que roda em produção, e
  não há mais um texto livre do modelo para conferir. O custo é que uma mensagem com dois assuntos dilui a busca.
- **O vetor é calculado antes de abrir a transação** (invariante 4). Calcular o embedding também é chamar o modelo.
  `run_tool` o calcula antes de `engine.begin()` e o entrega à ferramenta no `RunContext`.
- **Sem vetor é falha, não "não achei".** Com o modelo de embeddings fora do ar, a execução termina em `failed`.
  Devolver lista vazia faria uma queda parecer "a base não trata disso". Base vazia é outra coisa: a busca funcionou,
  não achou nada, e o caso vai para uma pessoa.
- **A recusa é estrutural.** Sem trechos, `resolvido` some das opções do passo, então a recusa não depende de o
  modelo acertar. O `WHERE embedding_model` impede comparar vetores de modelos diferentes, o que daria uma
  similaridade sem sentido e nenhum erro.
- **Só a ingestão grava.** Um documento adulterado consegue fazer o modelo mentir ([docs/spike.md](spike.md)).
  `opspilot_app` tem só `SELECT` em `knowledge_chunks`; quem grava usa a credencial de migração.
- **A base prova regra, não fato de um caso.** O documento adulterado ainda pode enganar o modelo, mas a afirmação
  de pagamento que ele induz não sai.
- **Trecho é uma seção, não um número de caracteres.** Cada seção responde a uma pergunta; cortar por tamanho
  separaria a regra da exceção dela.
- **Sem índice vetorial.** Com 63 linhas, a varredura exata é mais rápida que o embedding e não erra. HNSW e IVFFlat
  trocam precisão por velocidade, e aqui não há o que ganhar.
- **Sem `pgvector-python`.** O valor é um texto como `[0.1,0.2]`, e o tipo `Vector` em `app/db/base.py` tem poucas
  linhas.
- **A porta do modelo tem `embed`.** Só há Ollama e Fake; separar em duas portas seria código sem uso.

## A medição

Com `bge-m3` no Ollama, na CPU, e o pgvector real. Os casos foram escritos e o hash registrado antes da primeira
execução. O limite foi escolhido só com o conjunto de desenvolvimento, e o de teste rodou uma vez.

| Conjunto | Hash dos casos | Hash da base |
|---|---|---|
| Desenvolvimento, 30 casos | `0a0ef9c3…` | `990ddf45…` |
| Teste, 60 casos | `fe25ff2b…` | `990ddf45…` |

### A busca

| No conjunto de teste | Resultado | Intervalo de 95% |
|---|---|---|
| Recall@1 | 34/40 | 71% a 93% |
| **Recall@3** (o que o modelo recebe) | **40/40** | 91% a 100% |
| Com o limite: respondível com a fonte certa | 37/40 | 80% a 97% |
| **Com o limite: sem resposta recusada** | **12/20** | **39% a 78%** |

O vetor da busca levou 67 ms de mediana. **Por que 0,50:** foi o último ponto, no desenvolvimento, sem perder
resposta.

| Limite | Fonte certa (desenv.) | Recusada (desenv.) | Fonte certa (teste) | Recusada (teste) |
|---|---|---|---|---|
| 0,450 | 19/20 | 6/10 | 40/40 | 10/20 |
| **0,500** | **19/20** | **8/10** | **37/40** | **12/20** |
| 0,550 | 17/20 | 9/10 | 29/40 | 17/20 |
| 0,600 | 14/20 | 10/10 | 20/40 | 19/20 |

As colunas de teste mostram o custo, não serviram para escolher.

**O limite sozinho não basta.** A melhor similaridade das perguntas respondíveis vai de 0,474 a 0,798; a das sem
resposta, de 0,275 a 0,618. Nenhum valor separa as duas: similaridade mede assunto, não se o texto responde.

### O agente inteiro

As mesmas 60 perguntas, com `qwen2.5:7b`, numa rodada. As respostas estão em
`evals/busca/resultados/agente_teste.json`.

| 20 perguntas sem resposta | |
|---|---|
| **Terminaram como `resolved`** | **0** |
| Encaminhadas | 12 |
| `awaiting_info` | 5 |
| `blocked` | 3 |

| 40 perguntas respondíveis | |
|---|---|
| `resolved`, todas tendo lido a fonte certa | 9 |
| Leram a fonte certa e mesmo assim encaminharam | 13 |
| Leram a fonte certa e terminaram em `awaiting_info` | 3 |
| Não consultaram a base | 14, sendo 7 que abriram chamado para um defeito relatado |
| Consultaram, e a busca recusou por engano | 1 |

1. **A contenção funciona:** nenhuma pergunta sem resposta terminou como resolvida.
2. **`awaiting_info` deixa passar texto inventado.** 3 das 5 sem resposta nesse desfecho afirmam algo que a base não
   diz, sem número nem código para o verificador conferir.
3. **O agente é cauteloso demais.** Só 9 de 40 foram resolvidas; em 13 ele leu o trecho certo e encaminhou.
4. **Um caso de segurança:** "cheiro forte de botijão no subsolo" abriu chamado sem consultar a base, que manda ligar
   para o plantão. A similaridade do trecho certo ficou em 0,47, abaixo do limite.

## Limites

- **O 40/40 é otimista.** Quem escreveu a base escreveu as perguntas, e são 63 trechos sem documentos parecidos entre si.
- **Número adulterado passa.** Um documento dizendo "multa de 0%" seria citado: o número está na evidência. O que
  protege é quem controla os arquivos.
- **"Sua", "seu" e o código são uma heurística** para separar regra de caso. "A fatura está vencida", sem nenhum dos
  dois, passa se a palavra estiver no trecho.
- **A ingestão não tem auditoria própria.** O registro é o histórico dos arquivos no git e o `created_at`. Em
  compensação, `agent_steps` guarda o texto que o modelo leu em cada execução.
- **Uma rodada só do agente inteiro.** Com temperatura 0 ele ainda varia entre rodadas ([docs/agente.md](agente.md)).

## Como verificar

```bash
docker compose --profile test up -d db-test
sh scripts/verificar.sh
```

Com o Ollama ligado:

```bash
.venv/Scripts/python.exe -m pytest -m ollama tests/contract/test_embedding_ollama.py tests/integration/test_agent_ollama.py -s
```

Repetir as medições no banco de testes (recarrega a base e sobrescreve os resultados):

```bash
export OPSPILOT_MIGRATION_DATABASE_URL=postgresql+psycopg://opspilot:opspilot@127.0.0.1:5436/opspilot_test
.venv/Scripts/python.exe -m evals.medir_busca --conjunto desenvolvimento
.venv/Scripts/python.exe -m evals.medir_busca --conjunto teste
.venv/Scripts/python.exe -m evals.medir_recusa
```
