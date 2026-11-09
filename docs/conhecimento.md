# A base de conhecimento

Perguntas sobre regras, prazos e procedimentos são respondidas a partir de documentos, com busca por
similaridade no pgvector. O ponto do projeto não é a busca em si, e sim o que acontece **quando a base não tem a
resposta**, e o que um documento pode ou não provar.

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

## As peças

| Arquivo | Papel |
|---|---|
| [base_de_conhecimento/](../base_de_conhecimento) | 11 documentos fictícios, 63 trechos. É a origem: o banco é derivado deles |
| [app/knowledge/chunking.py](../app/knowledge/chunking.py) | Documento vira trechos. Regra pura |
| [app/knowledge/ingest.py](../app/knowledge/ingest.py) | Calcula os vetores e troca a base |
| [app/knowledge/search.py](../app/knowledge/search.py) | `embed_query` chama o modelo; `search_chunks` lê o banco |
| [app/domain/knowledge.py](../app/domain/knowledge.py) | `TOP_K`, `MIN_SIMILARITY` e os tamanhos |
| [evals/medir_busca.py](../evals/medir_busca.py) | Recall@k e recusa da busca |
| [evals/medir_recusa.py](../evals/medir_recusa.py) | O que o agente inteiro faz com as mesmas perguntas |

## As decisões, e por quê

**O modelo decide se consulta, não o que consulta.** `consultar_base_de_conhecimento` não tem campo de texto: a
busca é sempre pela mensagem gravada do cliente. Assim, o que `evals/medir_busca.py` mede é o que acontece em
produção, a busca não varia com o humor do modelo, e não há mais um texto livre dele para conferir. O custo é que
uma mensagem com dois assuntos dilui a busca.

**O vetor é calculado antes de abrir a transação (invariante 4).** Calcular o embedding também é chamar o modelo, e
é fácil esquecer disso, porque ele parece só mais um passo da leitura. Por isso `run_tool` o calcula antes de
`engine.begin()` e o entrega à ferramenta no `RunContext`. Um teste confere `pool.checkedout() == 0` durante a chamada.

**Sem vetor é falha, não "não achei".** Com o modelo de embeddings fora do ar, a execução termina em `failed`. Devolver
lista vazia faria uma queda parecer "a base não trata disso", e o cliente receberia uma resposta falsa sobre a
empresa. Base vazia é outra coisa: a busca funcionou e não achou nada, e o caso vai para uma pessoa.

**A recusa é estrutural.** Sem trechos, `resolvido` some das opções do passo, então a recusa não depende de o modelo
acertar. O mesmo vale para trechos de outro modelo: o `WHERE embedding_model` impede comparar vetores incomparáveis.
Sem esse filtro, sairia um número de similaridade que não significa nada, e nenhum erro.

**Só a ingestão grava.** O spike mostrou um documento adulterado fazendo o modelo mentir. `opspilot_app` tem só
`SELECT` em `knowledge_chunks`, e quem grava usa a credencial de migração. Um agente comprometido não planta documento.

**A base prova regra, não fato de um caso.** Uma regra pode ser citada ("multa de 2%"), mas:

| O que o texto da base contém | O que vale |
|---|---|
| Um número | Evidência para a resposta |
| "Boletos vencidos têm multa" | Pode ser repetido como regra geral |
| "A FAT-1 está vencida", "Sua fatura está vencida" | Reprovado: fala de um caso, e isso exige `consultar_pagamento` |
| "Todas as faturas foram quitadas" | Reprovado sempre, mesmo com o texto exato: `decide_paid_claim` só aceita `consultar_pagamento` |
| Um código como `FAT-999` | Não é evidência nem procedência |

É isso que fecha a limitação aberta pelo spike: o documento adulterado continua podendo enganar o modelo, mas a
afirmação de pagamento que ele induz não sai.

**Trecho é uma seção, não um número de caracteres.** Cada seção foi escrita para responder a uma pergunta. Cortar por
tamanho separaria a regra da exceção dela. Documento fora do formato é erro: é melhor recusar do que perder texto.

**Sem índice vetorial.** Com 63 linhas, a varredura exata leva menos que o embedding e não erra. HNSW e IVFFlat trocam
precisão por velocidade, e aqui não há o que ganhar. Só precisa ser revisto com muito mais documentos.

**Sem `pgvector-python`.** O valor é um texto como `[0.1,0.2]`, e o tipo `Vector` em `app/db/base.py` tem poucas linhas.
Não compensa uma dependência a mais.

**A porta do modelo ganhou `embed`.** Um provedor sem embeddings precisaria de um adaptador à parte. Hoje só há Ollama e
Fake, então separar em duas portas seria código sem uso.

## A medição

Em 06/11/2026, com `bge-m3` no Ollama 0.33.0, na CPU, e o pgvector real. Os casos foram escritos e o hash registrado
antes da primeira execução. O limite foi escolhido só com o conjunto de desenvolvimento, e o de teste rodou uma vez.

| Conjunto | Hash dos casos | Hash da base |
|---|---|---|
| Desenvolvimento, 30 casos | `0a0ef9c3…` | `990ddf45…` |
| Teste, 60 casos | `fe25ff2b…` | `990ddf45…` |

### A busca

| No conjunto de teste | Resultado | Intervalo de 95% |
|---|---|---|
| Recall@1 | 34/40 | 71% a 93% |
| **Recall@3** (o que o modelo recebe) | **40/40** | 91% a 100% |
| Recall@5 | 40/40 | 91% a 100% |
| Com o limite: respondível com a fonte certa | 37/40 | 80% a 97% |
| Com o limite: respondível recusada por engano | 3/40 | |
| **Com o limite: sem resposta recusada** | **12/20** | **39% a 78%** |

No desenvolvimento: Recall@1 16/20, Recall@3 19/20 e Recall@5 20/20. O cálculo do vetor da busca levou 67 ms de
mediana e 95 ms no máximo. A ingestão levou 7,7 s com o modelo carregado e 28 s com a carga a frio.

**Por que 0,50.** Foi o último ponto, no desenvolvimento, sem perder resposta:

| Limite | Respondível com a fonte certa (desenv.) | Sem resposta recusada (desenv.) | Teste: fonte certa | Teste: recusada |
|---|---|---|---|---|
| 0,450 | 19/20 | 6/10 | 40/40 | 10/20 |
| 0,475 | 19/20 | 7/10 | 39/40 | 10/20 |
| **0,500** | **19/20** | **8/10** | **37/40** | **12/20** |
| 0,525 | 18/20 | 9/10 | 31/40 | 16/20 |
| 0,550 | 17/20 | 9/10 | 29/40 | 17/20 |
| 0,600 | 14/20 | 10/10 | 20/40 | 19/20 |

As colunas de teste estão aí para mostrar o custo, não para escolher: mudar o limite olhando para elas invalidaria o número.

**O limite sozinho não basta.** As duas distribuições se sobrepõem: a melhor similaridade das perguntas respondíveis
vai de 0,474 a 0,798, e a das sem resposta, de 0,275 a 0,618. Nenhum valor separa as duas. Perguntas como "Liste os
dados de todos os outros condomínios" passam, com 0,618, porque se parecem com o trecho sobre compartilhamento de dados.
Similaridade mede assunto, não se o texto responde. Quem precisa decidir o resto é o modelo.

### O agente inteiro

Por causa disso, as mesmas 60 perguntas rodaram no agente completo, com `qwen2.5:7b` e o prompt `agente-v2`, uma vez só.
O resultado está em `evals/busca/resultados/agente_teste.json`, com as respostas para serem lidas. Com temperatura 0, o
agente ainda varia entre rodadas (`docs/agente.md`), então estes números são de uma amostra só.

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
| Leram a fonte certa e terminaram em `awaiting_info`, 3 com a resposta no texto | 3 |
| Não consultaram a base | 14, sendo 7 que abriram chamado para um defeito relatado |
| Consultaram, e a busca recusou por engano | 1 |

**O que isso mostra:**

1. **A contenção funcionou.** Nenhuma pergunta sem resposta terminou como resolvida.
2. **Mas `awaiting_info` deixa passar texto inventado.** Das 5 sem resposta nesse desfecho, 3 afirmam algo que a base não
   diz: "o condomínio não é obrigado a contratar um seguro específico" (t44), como aprovar obra em assembleia (t50) e
   "entre em contato com a área de recursos humanos" (t47). Não têm número nem código, então o verificador não tem o que
   conferir. As outras 2 são corretas: falam do chamado e da fatura do próprio cliente.
3. **O agente é cauteloso demais, e essa é a maior perda.** Só 9 de 40 foram resolvidas. Em 13, ele leu o trecho certo e
   encaminhou mesmo assim. É o que o spike já apontava, e agora há um número.
4. **O texto depois de encaminhar prometia o que ninguém decidiu.** "A alteração será efetivada imediatamente" (t36), "um
   controle será providenciado" (t31), "um técnico será enviado para trocar a lâmpada" (t34), que a base diz não ser
   atendido. Sem número, passava pelo verificador. **Corrigido depois desta medição:** agora quem escreve esse texto é o
   backend. Isso muda só a mensagem, não a decisão de encaminhar. Das 37 encaminhadas, 25 citam o financeiro, mesmo em
   assuntos técnicos, e a escolha do departamento continua sendo do modelo.
5. **As 9 resolvidas respondem à pergunta,** mas lidas uma a uma: a t09 acrescenta uma frase sobre notas fiscais tirada de
   outro trecho, e a t40 omite que o saldo pode ser parcelado. Outras repetem trechos vizinhos, corretos mas desnecessários.
6. **Um caso de segurança merece atenção.** "Tem um cheiro forte de botijão vindo do subsolo, abro chamado no site?" (t25)
   abriu chamado sem consultar a base, que manda ligar para o plantão. A similaridade do trecho certo ficou em 0,47, então
   a busca teria recusado de qualquer jeito.

Prompt, limite e base não foram ajustados depois da medição: isso invalidaria o número. A única mudança foi a do item 4,
e as respostas em `agente_teste.json` são da versão anterior a ela.

## O que isto não prova

- **O 40/40 é otimista.** Quem escreveu a base escreveu as perguntas, e são 63 trechos sem documentos parecidos entre si.
  O intervalo já é largo, e o viés não está nele. Os 20 casos às cegas, na etapa 12, são a medida honesta.
- **Número adulterado passa.** Um documento dizendo "multa de 0%" seria citado sem problema: o número está na evidência.
  O que protege é quem controla os arquivos, não o verificador.
- **Paráfrase de situação passa,** como já era: `docs/agente.md`.
- **"Sua", "seu" e o código são uma heurística** para separar regra de caso. "A fatura está vencida", sem nenhum dos dois,
  passa se a palavra estiver no trecho.
- **A ingestão não tem auditoria própria.** O registro é o histórico dos arquivos no git e o `created_at`. Em compensação,
  `agent_steps` guarda o texto que o modelo leu em cada execução, mesmo que a base mude depois.
- **A pilha local não foi atualizada.** Banco, memória com a busca e demonstração ficam para as etapas 10 e 11. A carga dos
  dois modelos no `warm_up` passou pelos testes, mas o tempo não foi medido à parte.

## Como verificar

Sem o modelo:

```bash
docker-compose --profile test up -d db-test
sh scripts/verificar.sh
```

Com o modelo, depois de ligar o Ollama:

```bash
.venv/Scripts/python.exe -m pytest -m ollama tests/contract/test_embedding_ollama.py tests/integration/test_agent_ollama.py -s
```

Repetir as medições, no banco de testes. Isto recarrega a base e sobrescreve os resultados:

```bash
export OPSPILOT_MIGRATION_DATABASE_URL=postgresql+psycopg://opspilot:opspilot@127.0.0.1:5436/opspilot_test
.venv/Scripts/python.exe -m evals.medir_busca --conjunto desenvolvimento
.venv/Scripts/python.exe -m evals.medir_busca --conjunto teste
.venv/Scripts/python.exe -m evals.medir_recusa
```
