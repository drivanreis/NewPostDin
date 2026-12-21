# Deploy AWS e Telegram Webhook

## Arquitetura

- API Gateway HTTP API fornece HTTPS para o painel FastAPI e para `POST /telegram/webhook`.
- Uma Lambda Python 3.12 executa o FastAPI com Mangum. Em `TELEGRAM_MODE=webhook`, o polling não inicia.
- `/telegram/webhook` exige o header `X-Telegram-Bot-Api-Secret-Token` e só processa updates do chat configurado.
- Solicitações do Telegram e do painel chamam a mesma Lambda em modo assíncrono para executar o pipeline fora do prazo de 30 segundos da HTTP API.
- A Lambda usa concorrência reservada de 1 e sincroniza SQLite, configuração, `.env` e rascunhos com o prefixo privado `newpostdin/state/` no bucket S3. O bucket precisa usar criptografia SSE-S3 e bloqueio de acesso público.
- O painel exige uma sessão administrativa assinada quando `APP_REQUIRE_AUTH=1`. A sessão expira em 12 horas.

## Build do pacote

Em PowerShell, com `uv` instalado:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build_lambda.ps1
```

O pacote Linux será criado em `.aws-build/newpostdin-lambda-v6/newpostdin-lambda.zip`. O diretório `.aws-build/` está ignorado pelo Git.

## Parâmetros da Lambda

O template `template.yaml` configura `TELEGRAM_MODE=webhook`, a URL pública do webhook, o bucket de estado e a autenticação administrativa. Antes de abrir o painel, configure no ambiente/stack:

- `APP_ADMIN_USERNAME`
- `APP_ADMIN_PASSWORD` com pelo menos 16 caracteres
- `APP_SESSION_SECRET` com pelo menos 32 caracteres aleatórios
- `TELEGRAM_WEBHOOK_SECRET` com 32–256 caracteres de `[A-Za-z0-9_-]`

Não grave os valores desses segredos no repositório. As credenciais Gemini, Telegram e LinkedIn são inseridas pelo painel autenticado e ficam no `.env` persistido no bucket privado e criptografado.

## Ativar o bot

1. Abra `ApiEndpoint` na saída do stack e entre com a credencial administrativa.
2. Na aba **Chaves (.env)**, configure Gemini, token e chat do Telegram e LinkedIn.
3. Use **Configurar webhook no Telegram**. O backend chama `setWebhook` com a URL HTTPS do stack, `secret_token` e os updates `message` e `callback_query`.
4. Envie `/solicitar_news` ao bot; aprove ou rejeite o rascunho recebido.

## GitHub Pages

O redirecionador só pode receber o endpoint depois que o stack existir. Copie a saída `ApiEndpoint` para a página estática do repositório e publique-a em `https://drivanreis.github.io/newpostdin/`.

## Limites

- O armazenamento S3 mantém uma cópia serializada dos dados locais para este monólito de usuário único. A concorrência 1 evita gravações simultâneas, mas esse desenho não substitui o modelo multiusuário com DynamoDB previsto para a V3.
- O login atual protege o painel com uma conta administrativa. RBAC e segregação de usuários/financeiro continuam na issue #12.
- O painel e o webhook compartilham o mesmo endpoint HTTPS público; as rotas do painel exigem sessão, enquanto o webhook exige o segredo do Telegram.
