# Modelo de uso individual e serverless

O NewPostDin é uma instalação individual. Cada proprietário configura seu próprio clone e seus próprios provedores; o projeto não fornece cadastro de assinantes, perfis por usuário, RBAC ou armazenamento de credenciais de terceiros.

## Fluxos disponíveis no código

- O painel FastAPI protege operações administrativas com uma sessão assinada quando `APP_REQUIRE_AUTH=1`.
- No modo AWS, `/telegram/webhook` valida `X-Telegram-Bot-Api-Secret-Token` e o processamento do update limita comandos ao `TELEGRAM_CHAT_ID` configurado.
- `/solicitar_news` é respondido por uma solicitação assíncrona e idempotente; estados `queued`, `running`, `completed` e `failed` são persistidos para recibos e recuperação de tarefas expiradas.
- O template Lambda define `TELEGRAM_MODE=webhook`; o listener local de polling existe para desenvolvimento e não é o fluxo serverless.
- O `index.html` na raiz é um encaminhador estático para a tela de login. O HTML não contém backend nem estado de usuário.

## Validação local

Os testes `tests/test_solicitar_news.py`, `tests/test_security_and_product.py` e `tests/test_aws_real_pipeline.py` cobrem segredo do webhook, autorização do chat, respostas duplicadas/ocupadas, enqueue, transições do worker e mensagens de erro. Esses testes usam fakes e não provam disponibilidade da API Gateway, Lambda, Telegram ou GitHub Pages.

## Verificações externas pendentes

Para afirmar que a instalação publicada atende o fluxo completo, o proprietário ainda precisa confirmar, na AWS e sem compartilhar credenciais: estado atual da stack, `TELEGRAM_MODE=webhook`, URL e segredo do webhook configurados, função Lambda e permissões de invocação, execução de uma solicitação de teste acompanhada nos logs e redirecionamento atual do GitHub Pages. Não há validação de produção neste relatório.
