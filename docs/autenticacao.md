# Autenticação, papéis e auditoria

## O que resolve

Duas portas de entrada, funcionários pelo painel e o n8n por chave de serviço, e uma regra só para decidir o que cada
um pode fazer. Toda ação relevante fica numa trilha que ninguém reescreve.

## Como funciona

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

As permissões estão em [app/domain/access.py](../app/domain/access.py). A rota pede uma permissão, nunca o nome de um
papel.

| Permissão | Leitor | Operador | Aprovador financeiro | Administrador | Chave de serviço |
|---|---|---|---|---|---|
| `requests:read` | sim | sim | sim | sim | se tiver o escopo |
| `requests:create` | | sim | | | se tiver o escopo |
| `dashboard:read` | sim | sim | sim | sim | |
| `approvals:read` | | | sim | sim | |
| `approvals:decide` | | | **sim** | | |
| `api_keys:manage` | | | | **sim** | |
| `audit:read` | | | | sim | |

## Como usar

Usuários de demonstração, um por papel, com senha aleatória que aparece só nesta saída:

```bash
docker compose run --rm migrate python -m app.db.demo_users
docker compose run --rm migrate python -m app.db.demo_users --redefinir-senhas
```

Rodar de novo não troca nada sem `--redefinir-senhas`, e o comando recusa produção. Login em `POST /v1/auth/login`;
o token vai no cabeçalho `Authorization: Bearer`. A chave do n8n sai de `python -m app.db.service_key`
([n8n.md](n8n.md)).

## Por que assim

- **O administrador não decide aprovações.** Quem controla os acessos não deve ser quem decide sobre os valores. A
  chave de serviço só pode ter os dois escopos de solicitação: uma chave vazada do n8n não aprova nada e não cria
  outras chaves. A migração repete essa lista num `CHECK`.
- **Rota sem regra é negada.** Uma dependência global ([app/api/access.py](../app/api/access.py)) procura a regra
  declarada com `@public`, `@authenticated` ou `@requires(...)`. Sem regra, 403 e um erro no log: esquecer a proteção
  vira defeito visível, não rota aberta. O teste percorre o OpenAPI e chama cada rota sem credencial.
- **O token não carrega o papel.** O papel é relido do banco a cada requisição: desativar um usuário ou tirar um papel
  vale na hora. Como não há lista de tokens revogados, o prazo é curto: 15 minutos, sem renovação.
- **HS256, com algoritmo fixado na verificação.** Só a API emite e confere, então não há por que gerenciar um par de
  chaves. O algoritmo nunca vem do cabeçalho do token, senão `alg: none` passaria. O segredo não tem valor padrão e
  precisa de 32 caracteres ou mais; o do `.env.example` é curto de propósito, para a API não subir sem trocá-lo.
- **Argon2id para senha, SHA-256 para chave.** Senha tem pouca entropia, então o hash precisa ser caro. A chave tem 256
  bits aleatórios: não há dicionário para atacar, e 64 MiB a cada chamada do n8n custariam caro à toa. A chave em claro
  só existe na resposta da criação.
- **Toda recusa responde igual.** Token vencido, adulterado ou de usuário inativo recebem o mesmo 401; e-mail
  inexistente, senha errada e usuário inativo, o mesmo corpo. Quem não existe também passa pelo Argon2, contra um hash
  falso, para o tempo não revelar quais e-mails têm conta.
- **Login com teto e bloqueio.** No máximo 2 verificações Argon2 ao mesmo tempo por processo (fila cheia vira 503 com
  `Retry-After`), e 5 senhas erradas em 15 minutos bloqueiam a conta, contadas na própria trilha. Corpo acima de 64 KiB
  é recusado antes de ser lido ([relatorio.md](relatorio.md)).
- **O autor da auditoria é parâmetro obrigatório, nunca um `ContextVar`.** Um valor definido numa dependência do
  FastAPI morre ao atravessar o threadpool, e a trilha sairia com autor nulo, sem erro. Cada rota passa o autor
  explicitamente, e o teste lê a linha gravada passando pela API inteira.
- **A auditoria tem lista do que pode entrar, não do que é proibido.** Ninguém enumera todo formato de CPF, telefone ou
  token. Em `details` só entram `reason`, `role` e `scopes`, com valores em minúsculas e sem espaço nem `@`: cabe um
  motivo, não cabe um e-mail, uma frase nem um JWT. No login recusado, o e-mail digitado não é gravado, porque às vezes
  é a senha no campo errado.
- **Só o que interessa entra na trilha.** Login, negação com autor conhecido, criação e revogação de chave, criação e
  troca de senha de usuário. Um 401 anônimo não entra: qualquer um encheria a tabela de graça.
- **O banco reforça tudo isso.** A API só lê `users`, então um defeito nela não cria um administrador. De uma chave, ela
  só altera `revoked_at`, por `GRANT` por coluna. Os usuários de demonstração usam a credencial de dono por isso.
- **Banco fora do ar responde 503, nunca acesso.** E o 422 não traz o campo `input`, que o FastAPI inclui por padrão e
  devolveria a senha recusada.

## Limites

- **Sem logout nem troca de senha pela API.** Um token vale até vencer, salvo se o usuário for desativado.
- **Sem rotação nem validade de chave.** Para trocar, cria-se outra e revoga-se a antiga. O banco não impede que
  `revoked_at` volte a nulo: quem garante é a API, que nunca envia esse comando.
- **Quem souber o e-mail de um funcionário consegue bloquear a conta dele por 15 minutos.** É o custo do bloqueio.
- **A igualdade de tempo no login não foi medida.** O teste prova que o Argon2 roda; medir exigiria amostragem que não
  cabe na suíte.
