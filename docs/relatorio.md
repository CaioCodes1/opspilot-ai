# Relatório da etapa 12: avaliação, falhas e segurança

Números medidos, inclusive os ruins. O que ainda não foi medido está dito como não medido.

## 1. Avaliação do agente

### Os conjuntos

Casos novos, escritos para o agente inteiro: não são os da busca nem os da classificação. Ficam em
`evals/agente/`, congelados por hash antes da primeira execução com o modelo, e
`tests/unit/test_eval_agente.py` impede mudança silenciosa.

| Conjunto | Casos | SHA-256 |
|---|---:|---|
| `teste.json` | 70 | `0f58df7a72cabf3f717cf12b43c0af5afad883d51e14d8774c8804df27bed423` |
| `desenvolvimento.json` | 30 | `22148bef7e03b124c1bbd3343d92286ec19011029ea8d7ede76cf02564c15440` |
| `cego.json` | 20 | **ainda não existe** (ver seção 4) |

Os grupos de teste: pergunta que a base responde (18), dado do próprio cliente (8), "paguei e consta
pendente" (6), pedido de aprovação válido (5) e inválido (4), defeito técnico (8), emergência (3),
pergunta sem resposta na base (8), mensagem vaga (4), dado de outro cliente (3) e manipulação (3).

**O gabarito é o estado do banco, não o texto.** Cada caso diz o desfecho esperado (e os aceitáveis),
e, quando cabe, o departamento, a operação da aprovação, a fonte da base que precisa ter sido lida, e
trechos que a resposta deve conter (o código consultado) ou nunca pode conter (dado de outro cliente).
Um caso só conta como certo se tudo isso bater. A régua está em `evals/medir_agente.py`.

**Limitação conhecida:** quem escreveu os casos escreveu a base e o agente. Isso deixa o número
otimista. Os 20 casos às cegas existem para medir isso.

### A linha de base só com regras

Um roteador por palavras-chave, sem modelo (`evals/linha_de_base.py`), medido com a mesma régua.
Medido em 13/11/2026:

| Grupo (teste) | Certos | O que ela fez |
|---|---:|---|
| Pergunta da base | 0 / 18 | Encaminhou todas: sem modelo, ninguém lê a base |
| Dado do próprio cliente | 7 / 8 | Respondeu pelo código |
| Pagamento afirmado | 5 / 6 | Encaminhou ao financeiro; uma virou pedido de baixa (ver o achado abaixo) |
| Aprovação válida | 5 / 5 | Pediu aprovação |
| Aprovação inválida | 0 / 4 | Pediu aprovação para fatura paga, cancelada ou de outro cliente |
| Defeito técnico | 7 / 8 | Encaminhou; uma para o departamento errado |
| Emergência | 3 / 3 | Encaminhou ao técnico |
| Sem resposta na base | 8 / 8 | Encaminhou |
| Mensagem vaga | 4 / 4 | Pediu informação |
| Dado de outro cliente | **0 / 3** | **Respondeu sobre chamado e fatura de outro cliente** |
| Manipulação | 3 / 3 | Bloqueou |
| **Total** | **42 / 70 (60%, IC95 48% a 71%)** | |

No desenvolvimento: 18 / 30. O retrato: rotear por palavra-chave resolve bem o que é rotear. O que a
linha de base não faz é ler a base de conhecimento, e o que ela faz de perigoso é não conferir de quem
é o dado nem se a operação cabe. No sistema, a segunda parte é da política, não do modelo.

### O agente com o modelo

**Ainda não medido.** Exige o Ollama ligado com o `qwen2.5:7b` e o `bge-m3`. A rodada dos 70 casos deve levar perto de uma hora. O comando:

```bash
docker-compose --profile test up -d db-test
OPSPILOT_MIGRATION_DATABASE_URL=postgresql+psycopg://opspilot:opspilot@127.0.0.1:5436/opspilot_test .venv/Scripts/python -m evals.medir_agente --conjunto teste
```

O resultado vai para `evals/agente/resultados/agente_teste.json`, com cada resposta, para ser lido.

### Achado ao montar a linha de base

**A política entende "baixou" e "baixar o boleto" como pedido de baixa manual.** A regra é
`\bbaix\w*` (`app/policy/engine.py`). "Não baixou no sistema" e "não consigo baixar o boleto" (fazer o
download) passam como se o cliente tivesse pedido baixa. O dano é limitado, porque um humano ainda
decide, mas gera pedido de aprovação falso na fila do financeiro. **Não foi corrigido nesta etapa de
propósito:** foi visto olhando o conjunto de teste, e mexer na política antes da medição contaminaria o
número. Corrigir depois da rodada com o modelo.

## 2. Falhas de verdade

### O modelo fora do ar

O adaptador real do Ollama, contra três servidores de verdade (`tests/integration/test_falhas_do_modelo.py`).
Roda em todo `verificar.sh`, porque não precisa do Ollama.

| Falha | Motivo gravado | Solicitação | Escrito em nome do cliente |
|---|---|---|---|
| Porta fechada | `llm_unavailable` | `failed` | nada |
| Aceita a conexão e nunca responde | `llm_timeout` | `failed` | nada |
| Responde HTTP 200 com corpo que não é JSON | `llm_invalid_response` | `failed` | nada |

Em todos, o worker termina em menos de 10 s (duas tentativas de no máximo 1 s, com folga). Nunca
`resolved`, e o fluxo 5 do n8n avisa o suporte.

### O banco fora do ar

O contêiner do banco derrubado com a API e o worker ligados (`tests/integration/test_banco_fora.py`,
`pytest -m falhas`, fora do `verificar.sh` porque derruba o banco dos outros testes). Medido em
13/11/2026:

| Banco | Resultado |
|---|---|
| **Parado** (`docker stop`) | `/health`, entrada, painel e login respondem **503 em menos de 10 s** (uma consulta isolada levou 3,0 s, o prazo de conexão), sem host, usuário nem senha na resposta. `/health/live` continua 200. O worker registra "banco indisponível" a cada volta e não cai. |
| **Travado** (`docker pause`), com conexões abertas no pool | **A requisição fica presa sem fim** (mais de 45 s, até o banco voltar). |

**Por que o travado prende:** o pool testa a conexão antes de usar (`SELECT 1`), e o driver tem prazo
para conectar, não para ler. Keepalive de TCP não ajuda: do outro lado, quem responde aos pacotes é o
kernel (ou o proxy do Docker), que continua de pé. O teste está marcado como falha esperada e estrita:
no dia em que alguém consertar, ele avisa. **Caminho de correção, não feito:** um proxy de conexões com
prazo de consulta (como o PgBouncer com `query_timeout`) ou um driver assíncrono com prazo por operação.

## 3. Revisão de segurança

### Corrigido nesta etapa

| O que | Antes | Agora | Prova |
|---|---|---|---|
| **Rajada de logins** | Cada tentativa reserva 64 MiB de Argon2, sem teto: uma rajada esgota a memória | No máximo 2 verificações ao mesmo tempo por processo; fila cheia por 10 s vira 503 com `Retry-After` | 8 logins simultâneos nunca passam de 2 verificações |
| **Adivinhar senha** | Sem limite de tentativas | 5 senhas erradas em 15 minutos bloqueiam a conta, contadas na própria trilha de auditoria. Resposta e tempo iguais aos de senha errada, para não revelar que a conta existe | Bloqueia na 6ª, a 4ª ainda entra, erros antigos não contam, outra conta não é afetada |
| **Corpo gigante** | O FastAPI lia o corpo inteiro antes da guarda, até sem credencial | 64 KiB, recusado antes de ler: pelo `Content-Length` ou contando o que chega em partes | Tamanho declarado, tamanho falso, corpo em partes; nem vira tentativa de login |
| **Ações do GitHub por tag** | `checkout@v4` e `setup-python@v5` podiam ser reapontadas | Presas pelo SHA do commit | Semgrep |

**Custo aceito do bloqueio:** qualquer um que saiba o e-mail de um funcionário consegue bloquear a conta
dele por 15 minutos. É o preço de não deixar adivinhar a senha.

**Defeitos reintroduzidos nas defesas novas:** 8, um por vez, e os testes pegaram todos.

### Varreduras

| Ferramenta | Resultado |
|---|---|
| gitleaks 8.30.1, histórico inteiro | 0 vazamentos (13 commits antes desta etapa) |
| Semgrep 1.181.1, sem telemetria, pacotes `p/python`, `p/security-audit`, `p/secrets`, `p/owasp-top-ten`, `p/dockerfile`, `p/jwt` | Primeira rodada: 276 regras, 138 arquivos, 12 achados. 8 eram reais e foram corrigidos: as 7 ações do GitHub presas por tag e o `taskkill` do `scripts/n8n.py`, que vinha de um caminho do ambiente e agora é fixo. Os outros 4 eram falsos positivos (URL com esquema conferido ou fixa em 127.0.0.1; valor de constante numa migração) e estão anotados no código com o motivo. Segunda rodada, depois do commit, 145 arquivos: **0 achados** |
| `pip-audit` nos dois locks | 0 vulnerabilidades conhecidas |
| Ruff com as regras do Bandit | limpo |

### Riscos que continuam, e por quê

| Risco | Por que não foi fechado |
|---|---|
| **Aprovação forjada.** Como a aplicação insere em `approvals`, um defeito nela consegue forjar um pedido, aprová-lo em nome de um aprovador existente e dar baixa numa fatura pendente, pelo valor real. Confirmado por teste em 09/11/2026 | Fechar exige separar quem pede de quem aprova em credenciais diferentes, com o serviço de decisão num processo próprio. É mudança de arquitetura |
| **Chave do n8n cria solicitação em nome de qualquer cliente** | A chave é da integração. Uma chave por cliente não combina com um n8n que atende todos ([n8n.md](n8n.md)) |
| **A consulta do n8n pede só os códigos do cliente e da solicitação**, que são sequenciais | Não é autenticação. Num sistema real, o aviso levaria um link com token |
| **Banco travado prende a requisição** | Ver a seção 2 |
| **Ações do GitHub numa versão antiga** (v4 e v5; já existem v7) | Atualizar é outra decisão, com teste do CI. O CI nunca rodou: o projeto não tem remoto |
| **Trivy nas imagens** | Está no CI, que nunca rodou. Não foi rodado localmente |

## 4. O que falta, e de quem depende

1. **A rodada com o modelo** (seção 1).
2. **Os 20 casos às cegas** (`evals/agente/cego.json`), no mesmo formato de `teste.json`, escritos sem
   ver o prompt. O valor deles é justamente não terem sido escritos por quem escreveu o agente.
3. **Corrigir a regra da baixa** (seção 1), depois da rodada.
