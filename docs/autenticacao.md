# Autenticação, papéis e auditoria

Duas portas de entrada e uma regra só para decidir o que cada um pode fazer.

```mermaid
flowchart LR
  N8N[n8n] -->|X-API-Key| G{enforce_access}
  DASH[Funcionário] -->|Bearer JWT| G
  G -->|sem regra declarada| F[403]
  G -->|credencial inválida| U[401]
  G -->|sem a permissão| F
  G -->|ok| R[Rota]
  R --> A[(action_history)]
  F -.->|negação com autor conhecido| A
```

## Quem pode o quê

Está em [app/domain/access.py](../app/domain/access.py). A rota pede uma permissão, nunca o nome
de um papel.

| Permissão | Leitor | Operador | Aprovador financeiro | Administrador | Chave de serviço |
|---|---|---|---|---|---|
| `requests:read` | sim | sim | sim | sim | se tiver o escopo |
| `requests:create` | | sim | | | se tiver o escopo |
| `dashboard:read` | sim | sim | sim | sim | |
| `approvals:read` | | | sim | sim | |
| `approvals:decide` | | | **sim** | | |
| `api_keys:manage` | | | | **sim** | |
| `audit:read` | | | | sim | |

O administrador **não** decide aprovações: quem controla os acessos não deve ser quem decide
sobre os valores. A chave de serviço só pode ter os dois escopos de solicitação; uma chave vazada
do n8n não aprova nada e não cria outras chaves. A migração repete essa lista num `CHECK`.

## As decisões, e por quê

**Rota sem regra é negada.** Uma dependência global ([app/api/access.py](../app/api/access.py))
roda em toda rota e procura a regra declarada com `@public`, `@authenticated` ou `@requires(...)`.
Sem regra, a resposta é 403 e fica um erro no log: esquecer a proteção vira um defeito visível, não
uma rota aberta. O teste percorre o OpenAPI e chama cada rota sem credencial, comparando com a lista
exata de rotas públicas. Ele não usa `app.routes`, que no FastAPI atual não lista as rotas incluídas.

**O token não carrega o papel.** A cada requisição, o papel é relido do banco. Custa uma leitura,
e em troca desativar um usuário ou tirar um papel vale na hora, sem esperar o token vencer. Como
não há lista de tokens revogados, o prazo é curto: 15 minutos, sem token de renovação.

**HS256, com algoritmo fixado na verificação.** Só a API emite e confere, então não há por que
gerenciar um par de chaves. O algoritmo nunca vem do cabeçalho do token, senão `alg: none` passaria.
O segredo não tem valor padrão e precisa de 32 caracteres ou mais, e o do `.env.example` é curto de
propósito, para a API não subir enquanto não for trocado.

**Argon2id para senha, SHA-256 para chave.** Senha tem pouca entropia, então o hash precisa ser
caro. A chave tem 256 bits aleatórios: não há dicionário para atacar, e 64 MiB a cada chamada do
n8n custariam caro à toa. A chave em claro só existe na resposta da criação. A busca é por igualdade
no hash, sem comparação de texto no Python.

**Toda recusa responde igual.** Token vencido, adulterado ou de usuário inativo recebem o mesmo
401; e-mail inexistente, senha errada e usuário inativo, o mesmo corpo. Quem não existe também passa
pelo Argon2, contra um hash falso, para o tempo de resposta não revelar quais e-mails têm conta.

**O autor da auditoria é um parâmetro obrigatório, nunca um `ContextVar`.** Um valor definido dentro
de uma dependência do FastAPI morre ao atravessar o threadpool, e a trilha sairia com o autor nulo,
sem erro. A identidade da requisição fica em `request.state`, e cada rota passa o autor explicitamente.
O teste que importa lê a linha gravada, passando pela API inteira.

**A auditoria tem lista do que pode entrar, não do que é proibido.** Ninguém consegue enumerar todo
formato de CPF, telefone ou token. Em `details` só entram as chaves `reason`, `role` e `scopes`, com
valores em minúsculas e sem espaço nem `@`: cabe um motivo, não cabe um e-mail, uma frase nem um JWT.
Chave nova é uma decisão explícita em [app/services/audit.py](../app/services/audit.py). No login
recusado, o e-mail digitado não é gravado, porque às vezes é a senha digitada no campo errado.

**Só o que interessa entra na trilha.** Login, negação com autor conhecido, criação e revogação de
chave, criação e troca de senha de usuário. Um 401 anônimo não entra: a tabela só cresce, e qualquer um
a encheria de graça.

**O banco reforça tudo isso.** A API só lê `users`, então um defeito nela não cria um administrador nem
promove ninguém. De uma chave existente, ela só altera `revoked_at`, por `GRANT` por coluna.

**Banco fora do ar responde 503, nunca acesso.** E a resposta 422 não traz o campo `input`, que o
FastAPI inclui por padrão e devolveria a senha recusada.

## Usuários de demonstração

```bash
docker-compose run --rm migrate python -m app.db.demo_users
docker-compose run --rm migrate python -m app.db.demo_users --redefinir-senhas
```

Um usuário por papel, com senha aleatória que aparece só nessa saída. Nenhuma senha fica no
repositório. Rodar de novo não troca nada sem `--redefinir-senhas`, e o comando recusa produção. Usa a
credencial de dono, porque a API não escreve em `users`.

## O que ainda falta

- **Sem limite de tentativas de login.** Cada tentativa custa 64 MiB por algum tempo, então muitas ao
  mesmo tempo também pesam na memória. Fica para a revisão de segurança, na etapa 12.
- **Corpo muito grande é lido antes da validação.** O limite de tamanho protege os campos, não a
  memória: um corpo de vários GB precisa ser barrado antes, por um proxy.
- **Sem logout nem troca de senha pela API.** Um token continua válido até vencer, salvo se o usuário
  for desativado.
- **Sem rotação nem validade de chave.** Para trocar, cria-se outra e revoga-se a antiga. O banco não
  impede que `revoked_at` volte a nulo: quem garante é a API, que nunca envia esse comando.
- **Chave de serviço ainda não está amarrada a um cliente.** Isso entra junto com `POST /v1/requests`.
- **Igualdade de tempo no login não foi medida.** O teste prova que o Argon2 roda; medir exigiria uma
  amostragem que não cabe na suíte.
