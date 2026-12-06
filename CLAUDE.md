# OpsPilot AI

Plano completo: `docs/planejamento.md`. Comandos: `README.md`.

## Como trabalhar aqui

- **Uma etapa por vez, e parar ao final.**
- Não criar módulos nem dependências antes da etapa que os usa.
- Nunca declarar teste aprovado sem executar. Nada de número inventado.

## Documentação

README e `docs/` dizem só o que o projeto resolve, o que faz, como usar, como foi feito e por que
cada escolha, com os números medidos como evidência. Ficam de fora o processo (etapas, datas de
sessão, quem pediu ou escreveu o quê, o que foi corrigido no caminho) e qualquer dado da máquina
(hardware, memória, programas abertos). Cada doc segue: o que resolve, como funciona, como usar,
por que assim, limites. Mudou o código, o doc muda junto.

## Invariantes

1. O modelo só propõe. Quem autoriza é a política determinística, no backend.
2. O `customer_id` vem do contexto autenticado, nunca da saída do modelo.
3. Ação financeira não existe no catálogo do agente: só o executor de aprovações a roda.
4. Nenhuma transação fica aberta durante chamada ao LLM.
5. A confiança declarada pelo modelo não decide nada; é só telemetria.
6. A cada passo, o backend restringe por gramática as ações e os desfechos possíveis
   (`docs/spike.md`): livre, o modelo local acertou 9/17; restrito, 15/17.
7. O prompt nunca contém segredo: o modelo revelou o canário com facilidade.

## Desenvolvimento

- Banco de testes na porta 5436 (em memória), banco da pilha na 5435, API na 8002.
- Mudou o esquema? Alembic na mão, e `op.f()` em nome de `CHECK` da migração. O papel
  `opspilot_app` só recebe o que for concedido na migração: tabela nova sem `GRANT` fica
  inacessível.
- `pytest` não coleta o que usa o modelo. Com ele ligado: `pytest -m ollama`.
