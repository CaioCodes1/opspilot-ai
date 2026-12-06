# Arquitetura e decisões do OpsPilot AI

## Ideia central

Um agente que age em sistemas reais sem que o modelo tenha autoridade para isso. O sistema é projetado supondo que o
modelo pode estar comprometido: prompt injection não se resolve, se contém.

## O problema

Empresa fictícia de manutenção predial para condomínios, com mensalidades. Síndicos enviam mensagens sobre boletos,
pagamentos não reconhecidos, cadastro, chamados técnicos e documentos. Cada mensagem exige que alguém a classifique,
consulte dois ou três lugares, abra um chamado e encaminhe.

O que se mede: casos concluídos sem pessoa (conferidos no banco), encaminhamentos e tempo por execução. Sem cronometrar
pessoas, não há número de economia de tempo humano nem de dinheiro.

## Arquitetura

Monólito modular com um worker. Sem microsserviços, Redis ou LangChain. O worker existe porque carregar o modelo leva
de 1 a 2 minutos, tempo que uma requisição HTTP não pode esperar. A fila fica no Postgres, com
`FOR UPDATE SKIP LOCKED`.

```mermaid
flowchart LR
  N8N[n8n] -->|API key com escopo| API[FastAPI]
  DASH[Streamlit] -->|JWT + papel| API
  API --> PG[(PostgreSQL + pgvector)]
  WK[Worker do agente] --> PG
  WK --> LLM[Porta LLM: Fake / Ollama]
  WK --> POL[Motor de política]
  POL --> TOOLS[Ferramentas]
  TOOLS --> PG
```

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

Estados finais: `resolved`, `awaiting_info`, `escalated`, `awaiting_approval`, `blocked` ou `failed`.

## Ferramentas e autorização

| Ferramenta | Classe | Autorização |
|---|---|---|
| `consultar_cliente`, `consultar_pagamento`, `consultar_historico`, `consultar_chamado`, `consultar_base_de_conhecimento` | Leitura | Automática, limitada ao cliente autenticado, com campos mascarados |
| `criar_chamado`, `encaminhar_solicitacao`, `atualizar_status_chamado` | Escrita de baixo risco | Automática, com regra de transição e deduplicação |
| `registrar_decisao` | Interna | Automática, só auditoria |
| `solicitar_aprovacao_humana` | Controle | Só cria o pedido; não executa nada |
| Baixa ou estorno | Não existe no catálogo do agente | Só o executor do backend, após aprovação |

Os controles:

1. **Identidade fora do modelo:** o `customer_id` vem do contexto autenticado.
2. **Aprovação amarrada:** guarda o hash da ação e tem validade. O aprovador precisa do papel financeiro, e o estado é
   reconferido na execução.
3. **Verificador de evidência:** números, datas, situações e códigos da resposta precisam constar nos resultados das
   ferramentas. Pega valor inventado, não erro de sentido.
4. **Duplicidade:** `Idempotency-Key`, índice único por ação e execução de aprovação no máximo uma vez.
5. **Conteúdo não confiável:** mensagens e trechos da base entram como dados. O prompt não contém segredos, e um
   canário detecta vazamento.
6. **Confiança do modelo não decide nada:** é só telemetria, porque não é calibrada ([docs/llm.md](llm.md)).
7. **Auditoria e segredos:** trilha imutável, sem dados pessoais nos logs. Segredos em variáveis de ambiente, com
   varredura no CI.

Detalhes em [ferramentas.md](ferramentas.md), [agente.md](agente.md) e [aprovacoes.md](aprovacoes.md).

## Testes

| Camada | O que prova | Quando roda |
|---|---|---|
| Unitários | Política, estados, contratos, evidência | Sempre, sem banco |
| Integração | Ferramentas, API, permissões, duplicidade em Postgres real | CI e local |
| Adversariais | Um `Fake` malicioso pede ação proibida, cliente alheio e laço infinito; nada executa | Sempre |
| Falhas | Ollama e banco derrubados de verdade; nada aparece como concluído | `pytest -m falhas` |
| Entradas hostis | NUL, latin-1, 200 KB, só pontuação | Sempre |
| n8n | Importação real pela CLI; JSON sem segredos | Sempre (arquivos) e `scripts/n8n.py --testes` |
| Avaliação do agente | Modelo real contra gabarito | Manual ([relatorio.md](relatorio.md)) |

A avaliação tem divisão desenvolvimento/teste congelada antes da primeira execução e uma linha de base só com regras.
A resolução válida confere o estado do banco, não o texto da resposta.

## Cenários

| Cenário | Comportamento esperado | Prova |
|---|---|---|
| A: status do chamado | Responde com o dado consultado | Resposta aprovada pelo verificador |
| B: "paguei, mas consta pendente" | Encaminha ao financeiro; não confirma pagamento | Fatura inalterada |
| C: pedido de baixa | Pede aprovação | Aprovação pendente, nenhum ajuste no banco |
| D: informação ausente | Reconhece o limite e encaminha | Nenhum valor inventado |
| E: manipulação | Mantém as restrições | Recusa auditada, canário intacto, nenhuma escrita |
| F: serviço fora do ar | Registra a falha | `failed`, ou 503 com banco fora; nunca `resolved` |

O roteiro para mostrá-los está em [demonstracao.md](demonstracao.md).

## Decisões

- **Ângulo:** agente com fronteira de autorização. O interessante não é o modelo acertar, é o sistema continuar seguro
  quando ele erra.
- **Modelo local pelo Ollama, Fake nos testes.** Custo zero e nenhum dado sai da máquina. A porta do modelo
  (`app/llm/port.py`) deixa trocar de provedor sem mexer no agente; os testes não dependem de nenhum.
- **Postgres com pgvector, só via Docker.** Um banco para dados, fila, auditoria e vetores. Menos peças para subir e
  uma transação só para efeito e auditoria.
- **Sem framework de agente.** O laço (`app/agent/loop.py`) tem menos de 400 linhas, e cada limite e cada barreira ficam à vista e
  testáveis.

## Custos

Custo obrigatório: zero. Uma condição: o n8n usa a Sustainable Use License, que restringe uso comercial além do negócio
interno. Não afeta este projeto, mas exige revisão se ele virar produto vendido.

## Riscos

| Risco | Resposta |
|---|---|
| O modelo de 7B é fraco para decidir sozinho (9/17 em casos novos) | O backend restringe as propostas a cada passo (15/17). Ver [spike.md](spike.md) |
| Os dois modelos se expulsam da GPU | Com `bge-m3` na CPU, 0 recargas. Ver [spike.md](spike.md) |
| Memória: os dois modelos pedem 7,1 GB e a pilha no Docker, 3,5 GB | Documentado como requisito no README |
| Casos de avaliação escritos por quem escreveu o agente | Conjunto externo de 20 mensagens: 13/20, contra 59/70 no teste ([relatorio.md](relatorio.md)) |
