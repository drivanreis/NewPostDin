# Deploy AWS e Telegram Webhook

## Arquitetura

- API Gateway HTTP API fornece HTTPS para o painel FastAPI e para `POST /telegram/webhook`.
- Uma Lambda Python 3.12 (`x86_64`) executa o FastAPI com Mangum. Em `TELEGRAM_MODE=webhook`, o polling e a reconciliação inicial não iniciam.
- `/telegram/webhook` exige o header `X-Telegram-Bot-Api-Secret-Token` e só processa updates do chat configurado.
- Solicitações do Telegram e do painel chamam a mesma Lambda em modo assíncrono para executar o pipeline fora do prazo de 30 segundos da HTTP API.
- Uma tabela DynamoDB on-demand mantém um único item de lock com owner, contador monotônico e lease; o item nunca é apagado, preservando o fencing token. Todas as invocações (inclusive GET) adquirem o lock antes de ler S3, e mutations/workers validam o owner e a versão antes de publicar estado. Um lease de 960 s excede o timeout máximo de 900 s da função.
- Enquanto outra invocação mantém o lock, chamadas HTTP recebem `503` com `Retry-After`; uma invocação assíncrona do worker lança erro para ativar o retry do Lambda. Isso preserva integridade, mas uma execução longa pode deixar painel e webhook ocupados por até 900 s.
- A Lambda sincroniza SQLite, configuração, `.env` e rascunhos com o prefixo privado `newpostdin/state/` no bucket S3. No runtime Lambda, SQLite usa journal mode `DELETE`; o snapshot faz checkpoint e não envia arquivos `-wal`/`-shm`. O bucket usa SSE-S3 e bloqueio de acesso público.
- Não há concorrência reservada porque a cota regional confirmada é 10; configurar concorrência reservada requer manter 100 execuções sem reserva. O lock serializa todo acesso ao snapshot, com indisponibilidade temporária de HTTP durante operações de até 900 segundos.
- O painel exige uma sessão administrativa assinada quando `APP_REQUIRE_AUTH=1`. A sessão expira em 12 horas.

## Build do pacote

Em PowerShell, com `uv` instalado:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build_lambda.ps1 -BuildName newpostdin-lambda-v9
```

O pacote Linux será criado em `.aws-build/newpostdin-lambda-v9/newpostdin-lambda.zip`. O diretório `.aws-build/` está ignorado pelo Git. A compilação usa apenas dependências de runtime de `requirements-lambda.txt`.

O objeto do pacote deve ser enviado ao bucket S3 existente antes do deploy e seu caminho informado em `CodeObjectKey`.

## Parâmetros da Lambda

O template `template.yaml` configura `TELEGRAM_MODE=webhook`, a URL pública do webhook, o bucket de estado e a autenticação administrativa. Antes de abrir o painel, configure no ambiente/stack:

- `AdminUsername` (padrão `admin`)
- `AdminPassword` com pelo menos 16 caracteres
- `SessionSecret` com pelo menos 32 caracteres aleatórios
- `TelegramWebhookSecret` com 32–256 caracteres de `[A-Za-z0-9_-]`

Não grave os valores desses segredos no repositório. As credenciais Gemini, Telegram e LinkedIn são inseridas pelo painel autenticado e ficam no `.env` persistido no bucket privado e criptografado.

## Ativar o bot

1. Abra `ApiEndpoint` na saída do stack e entre com a credencial administrativa.
2. Na aba **Chaves (.env)**, configure Gemini, token e chat do Telegram e LinkedIn.
3. Use **Configurar webhook no Telegram**. O backend chama `setWebhook` com a URL HTTPS do stack, `secret_token` e os updates `message` e `callback_query`.
4. Envie `/solicitar_news` ao bot; aprove ou rejeite o rascunho recebido.

## Conectar uma conta X

1. No Developer Portal do X, habilite OAuth 2.0 Authorization Code with PKCE e cadastre um callback. Para a Lambda, use `https://<ApiEndpoint-host>/api/x/oauth/callback`; localmente, `http://127.0.0.1:8000/api/x/oauth/callback`.
2. Na aba **Chaves (.env)**, salve `X_CLIENT_ID`, o `X_CLIENT_SECRET` se o app for confidential client e `X_REDIRECT_URI` exatamente igual ao callback cadastrado no X. Configure também `APP_SESSION_SECRET` com pelo menos 32 caracteres aleatórios se ainda não estiver configurado na stack.
3. Clique em **Conectar X (OAuth 2.0)** e autorize `tweet.read`, `tweet.write`, `users.read` e `offline.access`. O painel valida `state` e PKCE no callback; os tokens ficam no arquivo de estado privado, fora da resposta do navegador.
4. Use **Testar X** para validar a sessão. O backend renova tokens expirados quando há refresh token.

O fluxo usa `APP_SESSION_SECRET` para proteger o estado temporário OAuth. A variável aparece mascarada no painel e também pode ser configurada pela stack Lambda. Não coloque tokens OAuth em parâmetros de URL, no frontend ou em logs.

## GitHub Pages

O portal estático é publicado por GitHub Pages em `https://drivanreis.github.io/NewPostDin/` (o caminho `NewPostDin` usa maiúsculas). O botão de login aponta para a saída `ApiEndpoint` do stack. O caminho em minúsculas retorna 404.

Estado verificado em 2026-12-22: a stack `NewPostDin-v2` está `CREATE_COMPLETE` na região `us-east-1`; `GET /` retorna 303 e `GET /login` retorna 200. GitHub Pages está configurado para publicar a raiz da branch `feat/issue-7-aws-webhook`. A URL pública permanece no redirecionador atual até o próximo build de Pages.

## Limites

- O armazenamento S3 mantém uma cópia serializada dos dados locais para este monólito de usuário único. O lock DynamoDB evita leituras/gravações concorrentes de snapshots; operações concorrentes recebem `503` e precisam ser repetidas depois que o estado estiver livre. A fila assíncrona do Lambda tenta novamente erros do worker; recuperação após o limite de retry pode depender do próximo evento. Esse desenho não substitui o modelo multiusuário com DynamoDB previsto para a V3.
- O login atual protege o painel com uma conta administrativa. RBAC e segregação de usuários/financeiro continuam na issue #12.
- O painel e o webhook compartilham o mesmo endpoint HTTPS público; as rotas do painel exigem sessão, enquanto o webhook exige o segredo do Telegram.
