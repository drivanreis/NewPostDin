
### Execução da issue #1 — 2026-12-21

- Branch criada de `origin/main` atualizado: `feat/issue-1-docker` (base `2545866`).
- Commit: `5ac93e0 feat: containerize NewPostDin securely for #1`.
- Entregas: imagem roda como UID/GID 10001; comando inicia somente `src.web.app`, que mantém o listener Telegram no lifespan; Compose injeta `.env`, limita a porta publicada a `127.0.0.1:8000`, mantém volumes de config/data/output e usa restart `unless-stopped`; `.dockerignore` bloqueia arquivos de ambiente, bases e logs; `.env.example` contém apenas nomes com valores vazios; README documenta uso.
- Validação: suíte de `origin/main` 17 passed, 1 aviso de depreciação Starlette/httpx; Compose YAML e regras estáticas passaram; `git diff --check` passou.
- Limitação: Docker/Compose não está instalado (`docker` não é reconhecido); build e inicialização real do container ficam pendentes. Issue #1 permanece OPEN, sem PR nesta etapa.

### Estado remoto das issues (consulta 2026-12-21)

As issues #1–#12 estão OPEN no GitHub. #1 tem commit local `5ac93e0`, aguardando validação Docker. #7 está OPEN com PR #13 OPEN contra `main`; não há checks nem decisão de revisão. #8 requer validação das credenciais das plataformas. #9 permanece aberta para separar/revisar a aba social. #10 depende de endpoint HTTPS AWS e credenciais OAuth do X. Nenhuma issue foi fechada nesta rodada.

AWS: Console autenticado no projeto NewPostDin-v2; região observada `us-east-1`. Inventário somente leitura: zero funções Lambda, zero stacks CloudFormation e bucket existente `newpostdin-v2-state-773636830933-8c559d89`. A AWS CLI não tem credenciais (`aws sts get-caller-identity --region us-east-1` → `NoCredentials`). Nenhum recurso foi criado; #7 continua sem endpoint HTTPS real.
