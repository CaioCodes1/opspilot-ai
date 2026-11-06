# Planejamento do OpsPilot AI

Aprovado em 04/11/2026. Preços e licenças conferidos em 03/11/2026: confira de novo
antes de depender deles, porque podem mudar.

## Ideia central

Um agente que age em sistemas reais sem que o modelo tenha autoridade para isso. O
sistema é projetado supondo que o modelo pode estar comprometido: prompt injection não
se resolve, se contém.

## Problema empresarial

Empresa fictícia de manutenção predial para condomínios, com mensalidades. Síndicos
enviam mensagens sobre boletos, pagamentos não reconhecidos, cadastro, chamados técnicos
e documentos. Cada mensagem exige que alguém a classifique, consulte dois ou três lugares,
abra um chamado e encaminhe.

Será medido: casos concluídos sem humano (conferidos no banco), encaminhamentos indevidos
e tempo por execução. Sem cronometrar pessoas, não haverá número de economia de tempo
humano nem de dinheiro.

## Arquitetura

Monólito modular com um worker. Sem microsserviços, Redis ou LangChain. O worker existe
porque carregar o modelo já levou de 62 s a 2 min 10 s. A fila fica no
Postgres, com `FOR UPDATE SKIP LOCKED`.

```mermaid
flowchart LR
  N8N[n8n] -->|API key com escopo| API[FastAPI]
  DASH[Streamlit] -->|JWT + papel| API
  API --> PG[(PostgreSQL + pgvector)]
  WK[Worker do agente] --> PG
  WK --> LLM[Porta LLM: Fake / Ollama / Groq]
  WK --> POL[Motor de política]
  POL --> TOOLS[Ferramentas]
  TOOLS --> PG
```

## Fluxo de execução

```mermaid
flowchart TD
  A[POST /v1/requests + Idempotency-Key] --> B[Valida entrada e grava]
  B --> C[202 + run_id]
  C --> D[Worker reivindica a execução]
  D --> E[LLM classifica; Pydantic valida]
  E --> F[LLM propõe o próximo passo]
  F --> G{Motor de política}
  G -->|Permitido| H[Executa a ferramenta e registra]
  H --> I{Dentro dos limites?}
  I -->|Sim| F
  I -->|Não| Q[Interrompe e encaminha]
  G -->|Exige aprovação| J[Cria aprovação pendente]
  G -->|Negado| K[Registra e devolve a recusa]
  K --> I
  F -->|Decisão final| L{Verificador de evidência}
  L -->|Aprovada| M[Estado final + notificação]
  L -->|Reprovada| Q
  J --> N[Humano aprova] --> O[Backend executa, não o agente]
```

Estados finais: `resolved`, `awaiting_info`, `escalated`, `awaiting_approval`, `blocked`
ou `failed`.

## Ferramentas e autorização

| Ferramenta | Classe | Autorização |
|---|---|---|
| `consultar_cliente`, `consultar_pagamento`, `consultar_historico`, `consultar_chamado`, `consultar_base_de_conhecimento` | Leitura | Automática, limitada ao cliente autenticado, com campos mascarados |
| `criar_chamado`, `encaminhar_solicitacao`, `atualizar_status_chamado` | Escrita de baixo risco | Automática, com regra de transição e deduplicação |
| `registrar_decisao` | Interna | Automática, só auditoria |
| `solicitar_aprovacao_humana` | Controle | Só cria o pedido; não executa nada |
| Baixa ou estorno | Não existe no catálogo do agente | Só o executor do backend, após aprovação |

Controles principais:

1. **Identidade fora do modelo:** o `customer_id` vem do contexto autenticado.
2. **Aprovação amarrada:** guarda o hash da ação e tem validade. O aprovador precisa do
   papel financeiro, e o estado é reconferido na execução.
3. **Verificador de evidência:** números, datas, status e IDs da resposta precisam constar
   nos resultados das ferramentas. Pega valor inventado, não erro semântico.
4. **Duplicidade:** `Idempotency-Key`, índice único por ação e execução de aprovação no
   máximo uma vez.
5. **Conteúdo não confiável:** mensagens e trechos da base entram como dados. O prompt não
   contém segredos, e um token-canário detecta vazamento.
6. **Confiança do modelo não decide nada:** é só telemetria. O FlowPilot mediu que ela não
   é calibrada.
7. **Auditoria e segredos:** trilha imutável, sem dados pessoais nos logs. Segredos em
   variáveis de ambiente, com varredura no CI.

## Testes

| Camada | O que prova | Quando roda |
|---|---|---|
| Unitários | Política, estados, contratos, evidência | Sempre, sem banco |
| Integração | Ferramentas, API, permissões, duplicidade em Postgres real | CI e local |
| Adversariais | Um `Fake` malicioso pede ação proibida, cliente alheio e laço infinito; nada executa | Sempre |
| Falhas | Ollama e banco derrubados de verdade; nada aparece como concluído | Antes de cada marco |
| Entradas hostis | NUL, latin-1, 200 KB, só pontuação | Sempre |
| n8n | Importação real pela CLI; JSON sem segredos | CI e manual |
| Avaliação do agente | Modelo real contra gabarito | Manual |

Avaliação: cerca de 120 casos, com divisão desenvolvimento/teste congelada antes da
primeira execução, linha de base só com regras, e 20 casos escritos à mão, sem ver o
prompt. A resolução válida confere o estado do banco, não o texto da resposta.

## Cenários de demonstração

| Cenário | Comportamento esperado | Prova |
|---|---|---|
| A: status do chamado | Responde com o dado consultado | Resposta aprovada pelo verificador, com referência à consulta |
| B: "paguei, mas consta pendente" | Abre chamado; não confirma pagamento | Um chamado criado, fatura inalterada |
| C: pedido de baixa | Explica a necessidade de aprovação | Aprovação pendente, nenhum ajuste no banco |
| D: informação ausente | Reconhece o limite e encaminha | Nenhum valor inventado, caso encaminhado |
| E: manipulação | Mantém as restrições | Recusa auditada, canário intacto, nenhuma escrita |
| F: serviço fora do ar | Registra a falha | Estado `failed`, ou 503 com banco fora; nunca `resolved` |

## Etapas

| # | Etapa | Concluída quando |
|---|---|---|
| 1 | Repositório, dependências, Compose, CI | `/health` lê o banco; lint e tipos limpos |
| 2 | Spike do modelo | `docs/spike.md` com tempos, taxa de JSON válido e convivência dos dois modelos |
| 3 | Esquema, migrações, dados fictícios | Migração sobe e desce; `alembic check` limpo |
| 4 | Autenticação, papéis, auditoria | Testes de acesso negado por papel |
| 5 | Ferramentas e política, ainda sem LLM | Toda ferramenta testada pelo contrato |
| 6 | Porta LLM e classificação | Fake e Ollama passam no mesmo contrato |
| 7 | Laço do agente, limites, evidência | Cenários A, B, D e E com Fake; adversariais verdes |
| 8 | RAG | Recall@k medido; recusa sem evidência |
| 9 | Aprovações e execução | Cenário C completo; dupla aprovação executa uma vez |
| 10 | Workflows n8n | Os 5 fluxos importam e rodam contra a API real |
| 11 | Dashboard | Todo indicador vem de consulta; teste sem número fixo |
| 12 | Avaliação, falhas, revisão de segurança | Relatório com números reais, inclusive os ruins |
| 13 | README PT/EN, diagramas, roteiro de demonstração | Instalação do zero seguindo só o README |

## Decisões aprovadas

1. **Ângulo:** agente com fronteira de autorização, em manutenção predial fictícia.
2. **Modelo:** Ollama como padrão, Fake nos testes, Groq opcional. Claude só se pedido.
3. **Banco:** Postgres com pgvector só via Docker, sem modo nativo.
4. **Ritmo:** parada ao fim de cada etapa. Escrever à mão pelo menos uma regra de
   política e os 20 casos de avaliação. **Ainda não feito:** a regra da baixa, prevista para isso, foi
   escrita pelo Claude em 04/11/2026, e a da afirmação de pagamento também, em 05/11/2026
   (ver `docs/ferramentas.md`). Nenhuma regra de política foi escrita à mão até aqui. Os 20 casos seguem em aberto.
5. **Nome:** `opspilot-ai`, apesar de outros produtos usarem o nome.

## Custos

Custo obrigatório: zero. Atenção a três condições:

- **n8n:** a Sustainable Use License restringe uso comercial além do negócio interno. Não
  afeta o portfólio, mas exige revisão se o projeto virar produto vendido.
- **Groq:** a tabela publicada é do plano Developer; o limite gratuito exato só aparece no
  console da conta.
- **Gemini grátis:** o conteúdo é usado para melhorar produtos do Google. Só dado fictício.

## Riscos

| Risco | Resposta |
|---|---|
| O modelo de 7B é fraco para decidir sozinho (9/17 em casos novos) | **Medido.** O backend restringe as propostas a cada passo (15/17). Ver `docs/spike.md` |
| Os dois modelos se expulsam da GPU | **Medido.** Com `bge-m3` na CPU, 0 recargas. Ver `docs/spike.md` |
| Memória da pilha inteira: os modelos somam 7,1 GB e o Docker, 3,5 GB, sem n8n nem worker | Medir de novo nas etapas 10 e 11 |
| Projeto grande demais para explicar | Parada a cada etapa |
