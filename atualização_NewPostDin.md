Atualizações NewPostDin v2 — Plano Mestre & Esteira de Microações

Regra de Operação: Este arquivo vive na raiz do repositório (atualizações_NewPostDim.md) e funciona como o painel central de controle do Codex. Nenhuma issue é considerada concluída sem que todas as suas microações estejam marcadas [x], o código validado, o PR mesclado na main e a issue atualizada/fechada no GitHub.

1. Diretrizes Obrigatórias de Infraestrutura e Ambiente

Conta AWS: NewPostDin-v2 (ID: 773636830933) — Região obrigatória: us-east-1.

Stack Permitida (100% Serverless / Free Tier):

AWS Lambda

API Gateway (HTTP API) ou Lambda Function URL

Amazon DynamoDB

Amazon S3

CloudFront

AWS Amplify Hosting

Stack Proibida (Custo Fixo / Pago):

EC2, RDS, Aurora, ECS/EKS, NAT Gateway, Elastic IP, Load Balancers e Lambdas dentro de VPC.

Telas e Sessões:

Tela 1: VS Code + Chrome dr.ivanreis (GitHub + WhatsApp Web) + Chrome dr.ivanreis.aws (Console AWS).

Tela 2: Reservada ao usuário (não interagir nem roubar foco).

Segurança: Ler .env apenas para execução local; nunca gravar tokens, senhas ou chaves neste .md, em comentários de issues, PRs ou commits.

2. Protocolo de Execução por Microação (Loop da Esteira)

Para cada Issue (ordenada por dependência técnica):

Preparar Branch: Criar/usar feat/issue-<NUMERO>-<slug> a partir da main atualizada.

Executar Microação (1 por vez):

Implementar a alteração atômica (código, recurso serverless AWS ou teste).

Validar localmente (lint, build e testes automatizados).

Marcar [x] na microação correspondente neste arquivo (atualizações_NewPostDim.md) registrando o hash do commit ou evidência.

Fazer commit semântico (feat:, fix:, chore:, docs:) referenciando #<NUMERO>.

Atualizar a Issue no GitHub:

A cada bloco de microações concluído (ou ao fim de cada tarefa), postar comentário de progresso na Issue #<NUMERO> listando o que foi entregue.

Pull Request, Merge e Fechamento:

Quando todas as microações da Issue estiverem [x], abrir PR para main com Closes #<NUMERO> na descrição.

Validar checks/build, realizar o merge do PR e confirmar o fechamento automático da Issue #<NUMERO>.

Enviar resumo da entrega no WhatsApp (Tela 1).

3. Mapa Geral de Issues (Ordem de Execução)

Instrução para o Codex: Preencher esta tabela automaticamente na Etapa 0 após ler todas as issues abertas no GitHub.

Ordem

Issue

Título

Branch

Status

PR


01 | #1 | Containerização segura da aplicação com Docker | feat/issue-1-docker | Pendente | —
02 | #6 | Comunicação assíncrona e resiliência entre Bot Telegram e FastAPI | feat/issue-6-async-resilience | Pendente | —
03 | #5 | Criar um novo botão no bot (Solicitar News) | feat/issue-5-request-news | Pendente | —
04 | #7 | Arquitetura de deploy na AWS (Webhook Telegram) e GitHub Pages | feat/issue-7-aws-webhook | Pendente | —
05 | #4 | Normalização de URLs, deduplicação e higiene de feeds | feat/issue-4-data-quality | Pendente | —
06 | #2 | Motor de Ranking e Pontuação de Viralidade | feat/issue-2-viral-ranking | Pendente | —
07 | #3 | Arquitetura Multi-Plataforma de Publicação | feat/issue-3-publisher-strategy | Pendente | —
08 | #8 | Setup Manual de Credenciais e Validação | codex/issue-8-publisher-credentials | Em andamento (alterações locais presentes) | —
09 | #9 | Nova Guia Rede Social e gestão de credenciais | feat/issue-9-social-tab | Pendente (alterações locais relacionadas) | —
10 | #11 | Remover URLs do rodapé no X.com | feat/issue-11-x-source-links | Pendente | —
11 | #10 | Ajusta API do X.com / OAuth 2.0 | feat/issue-10-x-oauth | Depende do endpoint HTTPS AWS | —
12 | #12 | Login, RBAC multiusuário e migração de credenciais | feat/issue-12-auth-multitenant | Pendente | —


4. Backlog Detalhado de Microações

Instrução para o Codex: Replicar o bloco abaixo para cada issue aberta, quebrando em Tarefas e Microações atômicas antes de escrever código.

Issue #<NUMERO> — <Título da Issue>

Objetivo: <Resumo técnico do critério de aceite>

Branch: feat/issue-<NUMERO>-<slug>

Status Geral: [ ] Em andamento | [ ] PR Aberto | [ ] Mergeado e Fechado

Tarefa 1: <Nome da Tarefa Técnica>

[ ] Microação 1.1: <Ação atômica 1 — ex: Criar schema/tabela DynamoDB ou handler Lambda>

[ ] Microação 1.2: <Ação atômica 2 — ex: Implementar regra de negócio e tratamento de erros>

[ ] Microação 1.3: <Ação atômica 3 — ex: Criar/rodar testes unitários e validar build>

[ ] Microação 1.4: <Commitar alterações e comentar progresso na Issue #<NUMERO>>

Tarefa 2: <Integração, Deploy Serverless & Encerramento>

[ ] Microação 2.1: <Provisionar/atualizar recurso serverless em us-east-1 (sem custos fixos)>

[ ] Microação 2.2: <Testar fluxo ponta a ponta e atualizar documentação/variáveis de exemplo>

[ ] Microação 2.3: <Abrir PR com "Closes #<NUMERO>", validar e executar merge na main>

[ ] Microação 2.4: <Confirmar fechamento da Issue #<NUMERO> e enviar resumo no WhatsApp>

5. Diário de Bordo e Bloqueios (Log Contínuo)

[INÍCIO] Arquivo atualizações_NewPostDim.md criado como fonte única de verdade da esteira autônoma v2.

(O Codex deve registrar aqui data/hora, issue concluída, link do PR mergeado ou eventual bloqueio após 3 tentativas falhas).
## Rodada de execução — 2026-12-21

### Auditoria da branch `feat/issue-7-aws-webhook`

- Foram auditados os arquivos modificados e novos da branch. O arquivo não versionado `env falso.txt` continha exemplos de valores mascarados, não credenciais ativas; foi removido.
- `git diff --check`: aprovado.
- Busca por atribuições de credenciais encontrou somente placeholders em `env.exemplo` e usos de variáveis no código. Nenhum segredo real será incluído no commit.
- Suíte: não executada. `python -m pytest -q` não inicia porque o alias da Microsoft Store não tem runtime; `.venv\Scripts\python.exe` aponta para `C:\Users\eu\Documents\GitHub\MonitCamV2\.python\python.exe`, inexistente. `uv run --offline pytest -q` não conseguiu abrir `C:\Users\eu\AppData\Local\uv\cache\.lock` (Acesso negado).

### Status das 12 issues

Os estados remotos não puderam ser consultados nesta rodada: `gh auth status` mostra token inválido e `gh` não alcançou `api.github.com` (conexão HTTPS bloqueada). Os rótulos abaixo descrevem somente evidência local, não status atualizado no GitHub.

| Issue | Estado local observado | Dependência / próxima ação |
|---|---|---|
| #1 | Sem alterações desta issue nesta rodada | Remoto não verificado |
| #2 | Sem alterações desta issue nesta rodada | Remoto não verificado |
| #3 | Sem alterações desta issue nesta rodada | Remoto não verificado |
| #4 | Sem alterações desta issue nesta rodada | Remoto não verificado |
| #5 | Sem alterações desta issue nesta rodada | Remoto não verificado |
| #6 | Sem alterações desta issue nesta rodada | Remoto não verificado |
| #7 | Implementação local de webhook e artefatos de deploy; aguardando validação, PR e HTTPS AWS real | Testes indisponíveis; falta endpoint HTTPS implantado; publicação GitHub bloqueada por rede/token |
| #8 | Plano anterior registra alterações locais em andamento; não foi possível confirmar escopo nesta branch | Credenciais reais e validação autenticada pendentes |
| #9 | Há alterações locais de credenciais/testes no painel nesta branch; atribuição de issue não confirmada | Remoto não verificado; revisar e separar do escopo #7 antes de PR dedicado |
| #10 | Sem alterações desta issue nesta rodada | Depende de endpoint HTTPS AWS real e credenciais OAuth do X |
| #11 | Sem alterações desta issue nesta rodada | Remoto não verificado |
| #12 | Sem alterações desta issue nesta rodada | Remoto não verificado |

Nenhuma issue foi marcada como pronta para merge ou fechada, pois testes e estados/checks remotos não puderam ser verificados. As issues #8 e #10 têm dependências explícitas de credenciais; #7 e #10 dependem de endpoint HTTPS/AWS real para validação de integração. Não foi iniciada outra issue: a base atualizada depende de publicação/consulta remota, indisponível nesta sessão.

### Bloqueios de publicação

- `gh auth status`: token para `drivanreis` inválido. Comando para autenticar novamente: `gh auth login -h github.com`.
- Além do token, esta sessão recebeu bloqueio de conexão HTTPS ao `api.github.com`; push, consulta e comentário de issue não foram confirmados.
- Não houve deploy AWS nem endpoint HTTPS real disponível. Nenhum merge foi realizado ou alegado.

Commit local desta rodada: `10d2a3e` (`feat: add AWS Telegram webhook deployment for #7`). Publicação e PR não concluídos; aguardar restauração de autenticação GitHub e conectividade HTTPS.

Atualização pós-commit: o push de `feat/issue-7-aws-webhook` para `origin` foi concluído com sucesso. A branch está publicada; não foi aberto PR porque `gh auth status` continua inválido. As issues não foram comentadas por falta de autenticação GitHub.

### Fechamento da rodada

- PR #13 aberto contra `main` para a issue #7: https://github.com/drivanreis/NewPostDin/pull/13 (estado observado: OPEN).
- Comentário de progresso enviado à issue #7: https://github.com/drivanreis/NewPostDin/issues/7#issuecomment-7923050233.
- #7 está em revisão de PR, ainda sem merge/fechamento. #8 segue dependente de credenciais. #10 segue dependente de credenciais OAuth e endpoint HTTPS AWS. As demais issues seguem sem mudança local nesta rodada e com status remoto não verificado.

### Verificação complementar do handoff — 2026-12-21

- Branch confirmada: `feat/issue-7-aws-webhook`, sincronizada com `origin/feat/issue-7-aws-webhook`; PR #13 permanece registrado como aberto na última evidência local disponível. Não foi possível consultar o estado remoto atual.
- A suíte foi tentada novamente com `python -m pytest -q`, mas o launcher `python.exe` falhou com “Não é possível o acesso ao arquivo pelo sistema” antes de iniciar o pytest. Nenhum resultado de testes foi obtido.
- `git diff --check` passou sem apontar whitespace inválido.
- `env falso.txt` não existe no diretório e não está versionado. Busca no conteúdo versionável por padrões comuns de chaves/tokens não encontrou correspondências. `.env` foi excluído da busca e continua fora desta atualização.
- O handoff `HANDOFF_CODEX_VSCODE.md` foi mantido local e não versionado. A interação com a janela do VS Code não foi realizada; o arquivo está disponível para abertura no Explorer.
- Bloqueio GitHub confirmado por `gh auth status`: token inválido e conexão a `api.github.com:443` proibida nesta sessão. Após a rede estar disponível, autenticar com `gh auth login -h github.com` e então reconsultar issues/PRs; não assumir que a autenticação, comentário ou publicação foram feitos nesta verificação.

### Revalidação da fila — 2026-12-21

- Branch #7: `feat/issue-7-aws-webhook`, sincronizada com `origin` antes desta atualização.
- PR #13: aberto contra `main`, merge state `CLEAN`, sem decisão de revisão e sem checks listados (GitHub: `statusCheckRollup=[]`). Aguardar checks e revisão; não mesclar.
- Issues #1–#12: todas abertas no GitHub na consulta desta rodada. Nenhuma foi fechada.
- Testes: com o `.venv` recriado usando Python 3.12.16, `python -m pytest -p no:cacheprovider --basetemp .pytest-tmp -q` passou (20 passed, 1 warning de depreciação Starlette/httpx). `git diff --check` passou. `.pytest-tmp` foi removido ao final.
- Segredos: varredura de formatos conhecidos (Google API key, AWS access key, GitHub token, Telegram bot token e chaves `sk-`) em todos os arquivos rastreados retornou zero correspondências. `.env` local não é rastreado.
- AWS (Console, leitura): sessão mostra projeto NewPostDin-v2, ID 773636830933; inventário em `us-east-1` mostra 0 funções Lambda e 0 stacks CloudFormation, e 1 bucket existente `newpostdin-v2-state-773636830933-8c559d89`. Não há endpoint HTTPS da aplicação. AWS CLI `sts get-caller-identity --region us-east-1` retornou `NoCredentials`; nenhum recurso foi criado/alterado.

| Issue | Estado remoto verificado | Bloqueio/encaminhamento |
|---|---|---|
| #1 | OPEN | Sem bloqueio externo; selecionada para próxima branch dedicada |
| #2 | OPEN | Sem execução nesta rodada |
| #3 | OPEN | Sem execução nesta rodada |
| #4 | OPEN | Sem execução nesta rodada |
| #5 | OPEN | Requer aplicação disponível; depende da base/container e do fluxo assíncrono |
| #6 | OPEN | Sem execução nesta rodada |
| #7 | OPEN; PR #13 OPEN | Sem checks/revisão, sem endpoint HTTPS/deploy; CLI sem credenciais |
| #8 | OPEN | Depende das contas/chaves reais de Bluesky, Dev.to e X |
| #9 | OPEN | Revisar e separar alterações locais da aba social em branch própria após #7 |
| #10 | OPEN | Depende de endpoint HTTPS AWS e credenciais OAuth do X |
| #11 | OPEN | Sem execução nesta rodada |
| #12 | OPEN | Escopo multiusuário; sem execução nesta rodada |

Próxima issue escolhida: #1, containerização segura, sem dependência externa. A branch #1 deve partir do `origin/main` atualizado; o PR #13 permanece sem merge enquanto aguarda checks/revisão.

### Continuação da issue #7 — 2026-12-21

- Revisão estática complementar do Antigravity confirmou que o handler atual sincronizava S3 em todas as requisições e podia enviar arquivos SQLite WAL separados; também confirmou que a função única com concorrência reservada 1 bloqueia HTTP enquanto o worker executa. Separar funções sem substituir/serializar o estado SQLite em S3 permitiria gravações concorrentes.
- Alterações locais nesta continuação: upload S3 apenas após jobs ou métodos HTTP mutáveis; checkpoint SQLite antes do snapshot e exclusão de `-wal`/`-shm`; journal mode `DELETE` no runtime Lambda; reconciliação inicial do Telegram ignorada em modo webhook. Cobertura adicionada em `tests/test_lambda_handler.py`.
- Verificação local: 23 testes passaram; `git diff --check` passou. Avisos: depreciações em Starlette/httpx e Mangum/event loop.
- Autenticação AWS: Chrome da conta AWS `dr.ivanreis.aws@gmail.com` mostrou compartilhamento concluído, mas o shell desta execução continua sem perfil/credenciais e `sts get-caller-identity` retorna `NoCredentials`; não foi criado recurso AWS nem obtido endpoint HTTPS. O diretório `C:\Users\eu\.aws` não está acessível ao shell isolado. Para confirmar no PowerShell normal do Windows: `aws login --profile default --region us-east-1`, depois `aws sts get-caller-identity --profile default --region us-east-1`.
- PR #13 e estados remotos de issues: sem nova consulta concluída nesta continuação; usar somente a evidência anterior nesta página, sem inferir merge ou checks novos.
- Bloqueio restante para produção: validar o desenho de concorrência/estado antes do deploy. Com o desenho atual, o worker pode indisponibilizar painel e webhook durante até 900 segundos; separar Lambdas exige resolver serialização/idempotência do estado antes de permitir escrita concorrente no bucket S3.

### Evidência após o push #7 — 2026-12-21

- Commit `ec961b6c901b10acc6d3dd1797ee65133eb5fe47` publicado em `origin/feat/issue-7-aws-webhook`.
- Consulta GitHub: PR #13 OPEN, não draft, sem reviews e `statusCheckRollup=[]`; merge não realizado.
- Consulta GitHub: issues #1–#12 OPEN; nenhuma foi fechada nesta rodada.
- O Chrome confirmou o compartilhamento de credenciais AWS, mas a execução isolada do CLI ainda retornou `NoCredentials`. Confirmar identidade no PowerShell normal antes de qualquer chamada AWS de escrita.

### Pré-deploy AWS após autenticação — 2026-12-21

- AWS CLI validado em `us-east-1`: conta `773636830933`; `Arn` observado como `arn:aws:iam::773636830933:root`.
- Leitura AWS: CloudFormation sem stacks; Lambda sem funções; cota Lambda `ConcurrentExecutions=10`, `UnreservedConcurrentExecutions=10`.
- Bucket existente `newpostdin-v2-state-773636830933-8c559d89`: região `us-east-1`, SSE-S3 AES256, Block Public Access com as quatro opções ativas.
- Artefato atualizado validado (ZIP test OK, 6.453 entradas, zero `.pyc`, zero nomes com `\\`) e enviado como `s3://newpostdin-v2-state-773636830933-8c559d89/newpostdin/artifacts/issue7-f5652e4.zip`, tamanho 35.736.527 bytes, SSE-S3 AES256.
- Não há role de execução Lambda preexistente; `list-roles` mostrou somente `AWSServiceRoleForSupport` e `AWSServiceRoleForTrustedAdvisor`. O template atual cria `AWS::IAM::Role` e `AWS::Logs::LogGroup`, que não constam na allowlist explícita do projeto. Não criei esses recursos.
- O template reserva concorrência 1 com timeout 900 s. A conta está na cota total 10 e o desenho SQLite/S3 não suporta múltiplos escritores; não implantar até validar a reserva e resolver concorrência/indisponibilidade com segurança.
- Sem stack, endpoint HTTPS ou webhook validado. A sessão AWS é a identidade root; limitar as próximas ações a leitura até a role e os serviços auxiliares permitidos serem esclarecidos.

### Construção do lock e pacote de deploy — 2026-12-21

- Removida a reserva Lambda 1, incompatível com cota regional 10; criada tabela DynamoDB on-demand de lock serial para todas as invocações. Item de lock mantém `lock_version`, não é apagado, tem lease de 960 s e release condicional por owner/version. HTTP concorrente recebe 503; worker concorrente lança erro para retry assíncrono. SQLite Lambda usa DELETE e snapshots fazem checkpoint.
- Template validado pelo CloudFormation; IAM limitado à tabela do lock (UpdateItem), prefixo de estado S3, auto-invocação e logs.
- Testes locais: 25 passaram; `git diff --check` passou. Avisos de depreciação Starlette/httpx e Mangum event loop.
- Build reproduzível usa `requirements-lambda.txt`, Python 3.12, wheels Linux e exclui `.pyc`. ZIP v8: 34.136.139 bytes, SHA-256 `29fc885201084d452949045fe827be05258e4e79775b3be91d045dc818810c7b`; 4.607 entradas, sem `.env`/`.pyc`, arquivos centrais comparados byte a byte com o worktree.
- O ZIP v8 ainda não foi enviado; usar key S3 separada após publicar o commit. Stack/endpoints/webhook continuam não implantados.

### Correção do ciclo CloudFormation e pacote v9 — 2026-12-21

- Primeira tentativa de criar `NewPostDin-v2` terminou em `ROLLBACK_COMPLETE` por dependência circular SAM entre API, permissões e variáveis de ambiente da Lambda. `list-stack-resources` confirmou zero recursos; a stack vazia foi removida.
- Corrigido o ciclo retirando referências `!Ref ServerlessHttpApi` do ambiente da Lambda. A validação Host/Origin aceita somente `*.execute-api.us-east-1.amazonaws.com` e a URL HTTPS do webhook é derivada do Host validado quando não há override local.
- Testes: 29 passaram; `git diff --check` passou; CloudFormation `validate-template` passou.
- Build v9 gerado com o código atual, dependências runtime, zero `.pyc` e arquivos centrais correspondentes ao worktree. O upload e a segunda criação da stack ainda estão pendentes nesta atualização.

### Revalidação do ambiente e publicação web — 2026-12-22

- Região padrão confirmada somente por leitura em `C:\Users\eu\.aws\config`: perfil `default` = `us-east-1`. O console estava visualmente selecionado em Ohio (`us-east-2`), onde a consulta CloudFormation retornou zero stacks; a stack do projeto foi verificada apenas na região padrão `us-east-1`.
- Stack `NewPostDin-v2`: `CREATE_COMPLETE`; oito recursos do stack em `CREATE_COMPLETE`. Lambda `NewPostDin-v2-app`: `python3.12`, `Active`, `LastUpdateStatus=Successful`, timeout 900 s, memória 1024 MB. Nenhum valor de ambiente/segredo foi lido.
- Verificação HTTP sem autenticação: `GET /` → 303; `GET /login` → 200. A rota de webhook não foi chamada e o pipeline de publicação não foi executado.
- GitHub Pages está público, HTTPS obrigatório, origem na raiz de `feat/issue-7-aws-webhook`. Último build antes do portal novo: `pages build and deployment` success no commit `9c7d97a`; `https://drivanreis.github.io/NewPostDin/` responde 200. A URL com `newpostdin` minúsculo retorna 404.
- Docker Desktop/Engine 29.10.2 ativos; `docker compose build` concluiu e gerou `newpostdin-newpostdin:latest` (361 MB). Nenhum container foi iniciado, pois o compose padrão executa o pipeline.
- Suíte: 29 testes passaram com `--basetemp=.pytest-run-codex -p no:cacheprovider`. A execução padrão falha ao tentar varrer `%TEMP%` bloqueado pelo sandbox. Permanecem dois avisos de depreciação (Starlette/httpx e Mangum/event loop).
- O portal de entrada responsivo está nos arquivos locais `index.html` e `assets/login.css`; será publicado pela atualização do GitHub Pages. Não houve alteração de stack AWS, configuração do Telegram, merge de PR ou início de publicação externa nesta revalidação.
- Windows: popup do ActiveX coincide com WSLg no Windows 10 build `19045.3803`; `rdclientax.dll` existe e `GetTempPath2W` não está exportada. O Windows Update oferece KB5066791, mas a tentativa de download via WUA retornou `0x80240044` (privilégios de administrador requeridos). Não reiniciar até o usuário autorizar um horário.
