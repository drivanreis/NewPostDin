# Deploy AWS e Telegram Webhook

## Arquitetura

- API Gateway HTTP API fornece HTTPS para as rotas HTTP normais do painel FastAPI e para `POST /telegram/webhook`.
- Uma Lambda Python 3.12 (`x86_64`) executa o FastAPI com Mangum. Em `TELEGRAM_MODE=webhook`, o polling e a reconciliação inicial não iniciam.
- `/telegram/webhook` exige o header `X-Telegram-Bot-Api-Secret-Token` e só processa updates do chat configurado.
- Solicitações do Telegram e do painel chamam a mesma Lambda em modo assíncrono para executar o pipeline fora do prazo de 30 segundos da HTTP API.
- Uma tabela DynamoDB on-demand mantém um único item de lock com owner, contador monotônico e lease; o item nunca é apagado, preservando o fencing token. Requisições com estado adquirem o lock antes de ler S3, e mutations/workers validam o owner e a versão antes de publicar estado. Arquivos em `/static/` não dependem do snapshot e passam sem lock. Um lease de 960 s excede o timeout máximo de 900 s da função.
- O navegador carrega os dados do painel em sequência para respeitar o lock do snapshot SQLite/S3. Arquivos estáticos são servidos sem adquirir esse lock. Durante uma gravação de estado, chamadas HTTP concorrentes ainda podem receber `503` com `Retry-After`; o worker assíncrono pede retry à Lambda se não conseguir adquirir o lock.
- A Lambda sincroniza SQLite, configuração, `.env` e rascunhos com o prefixo privado `newpostdin/state/` no bucket S3. No runtime Lambda, SQLite usa journal mode `DELETE`; o snapshot faz checkpoint e não envia arquivos `-wal`/`-shm`. O bucket usa SSE-S3 e bloqueio de acesso público.
- Não há concorrência reservada porque a cota regional confirmada é 10; configurar concorrência reservada requer manter 100 execuções sem reserva. O lock serializa todo acesso ao snapshot, com indisponibilidade temporária de HTTP durante operações de até 900 segundos.
- O painel exige uma sessão administrativa assinada quando `APP_REQUIRE_AUTH=1`. A sessão expira em 12 horas.
- No primeiro acesso, `Admin/Admin` só abre o cadastro inicial de uma conta proprietária. O formulário guarda e-mail, telefone internacional e senha; um código alfanumérico de seis caracteres confirma o acesso ao chat privado do bot Telegram já configurado. Depois disso, cada login exige senha e código MFA enviado ao mesmo chat. O cadastro é de uma única conta, sem RBAC ou usuários adicionais.
- A tela de login oferece recuperação de senha para a conta proprietária. O proprietário informa o e-mail ou telefone cadastrado, confirma um código enviado ao chat privado do Telegram e define uma nova senha; o código expira em 10 minutos, aceita no máximo cinco tentativas, e sessões anteriores são invalidadas após a troca.
- O e-mail e o telefone são identificadores/dados de contato da conta; o fluxo do bot comprova acesso ao chat privado do Telegram, não valida a posse da caixa postal nem do número telefônico.
- A senha da conta proprietária exige ao menos 8 caracteres, incluindo maiúscula, minúscula, número e um especial entre `!@#$`. O hash scrypt e desafios de código ficam no SQLite persistido pelo snapshot S3.

## Build do pacote

Em PowerShell, com `uv` instalado:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build_lambda.ps1 -BuildName newpostdin-lambda-v9
```

O pacote Linux será criado em `.aws-build/newpostdin-lambda-v9/newpostdin-lambda.zip`. O diretório `.aws-build/` está ignorado pelo Git. A compilação usa apenas dependências de runtime de `requirements-lambda.txt`.

O objeto do pacote deve ser enviado ao bucket S3 existente antes do deploy e seu caminho informado em `CodeObjectKey`.

## Parâmetros da Lambda

O template `template.yaml` configura `TELEGRAM_MODE=webhook`, a URL pública do webhook, o bucket de estado e a autenticação administrativa. Antes de abrir o painel, configure no ambiente/stack:

- `SessionSecret` com pelo menos 32 caracteres aleatórios
- `TelegramWebhookSecret` com 32–256 caracteres de `[A-Za-z0-9_-]`
- `TELEGRAM_BOT_TOKEN` e `TELEGRAM_CHAT_ID` configurados para o bot e o chat privado do proprietário, para enviar os códigos de cadastro e MFA.

Não grave os valores desses segredos no repositório. As credenciais Gemini, Telegram e LinkedIn são inseridas pelo painel autenticado e ficam no `.env` persistido no bucket privado e criptografado.

## Ativar o bot

1. Abra `ApiEndpoint` na saída do stack e entre com a credencial administrativa.
2. Na aba **Chaves (.env)**, configure Gemini, token e chat do Telegram e LinkedIn.
3. Use **Configurar webhook no Telegram**. O backend chama `setWebhook` com a URL HTTPS do stack e registra no menu do bot o comando `/solicitar_news`, que enfileira o mesmo pipeline real do botão **Executar Modo Real**. O webhook recebe mensagens e callbacks do Telegram; o painel continua usando as rotas HTTP normais da API.
4. Envie `/solicitar_news` ao bot; aprove ou rejeite o rascunho recebido.

## GitHub Pages

O portal estático é publicado por GitHub Pages em `https://drivanreis.github.io/NewPostDin/` (o caminho `NewPostDin` usa maiúsculas). A raiz redireciona automaticamente para `/login` no endpoint da API; o caminho em minúsculas retorna 404.

Estado verificado em 2026-12-22: a stack `NewPostDin-v2` está `CREATE_COMPLETE` na região `us-east-1`; `GET /` retorna 303 e `GET /login` retorna 200. GitHub Pages está configurado para publicar a raiz da branch `feat/issue-7-aws-webhook`. A URL pública permanece no redirecionador atual até o próximo build de Pages.

## Limites

- O armazenamento S3 mantém uma cópia serializada dos dados locais para este monólito de usuário único. O lock DynamoDB evita leituras/gravações concorrentes de snapshots; durante a execução do worker, as rotas que dependem do estado ainda podem receber `503` até o snapshot ser liberado. A fila assíncrona do Lambda tenta novamente erros do worker; recuperação após o limite de retry pode depender do próximo evento. Esse desenho não substitui o modelo multiusuário com DynamoDB previsto para a V3.
- O login atual protege o painel com uma conta administrativa. RBAC e segregação de usuários/financeiro continuam na issue #12.
- O painel e o webhook compartilham o mesmo endpoint HTTPS público; as rotas do painel exigem sessão, enquanto o webhook exige o segredo do Telegram. O webhook substitui a consulta periódica `getUpdates`; ele não é o transporte das demais funções do painel.
