# Atualização da fila NewPostDin

Consulta local e validações: 2026-12-21.

## Issue #1 — Docker

- Branch: `feat/issue-1-docker`, baseada em `main` no commit `2545866`.
- Commits existentes: `5ac93e0 feat: containerize NewPostDin securely for #1` e `691484c docs: record issue queue and container validation`.
- Docker Desktop 4.103.0 instalado e iniciado. `docker --version` retornou 29.10.2; `docker compose version` retornou v5.8.1.
- `docker compose build` concluído com sucesso, produzindo `newpostdin-newpostdin:latest`.
- Smoke test da imagem passou com Python 3.12.16, compilação de `src/web/app.py` e UID 10001 (não-root). O serviço não foi iniciado.
- Suíte local: 17 passed, 1 aviso Starlette/httpx. Pytest usa `-p no:cacheprovider --basetemp=.pytest-issue1-block1-resume` porque o diretório temporário padrão do Windows não é acessível neste ambiente.
- `git diff --check`: passou.
- `.dockerignore` exclui `.env`, `.env.*`, bases e logs do contexto. Varredura de 49 arquivos versionados encontrou zero correspondências para padrões de chaves AWS, chaves privadas, Google API, Telegram e GitHub.
- Issue #1 está pronta para PR após validação local. Nenhum PR foi aberto: `gh auth status` informa token GitHub inválido e as chamadas à API falharam por acesso de rede bloqueado. Nenhum serviço Compose foi iniciado.

## Estado das 12 issues

Última consulta remota registrada em 2026-12-21: issues #1–#12 estavam OPEN. Não foi possível atualizar essa consulta nesta retomada: o token `gh` está inválido e a rede bloqueou as consultas à API. Portanto, os estados abaixo são os últimos conhecidos, não uma confirmação atual.

| Issue | Último estado conhecido | Situação / bloqueio |
| --- | --- | --- |
| #1 | OPEN | Validação Docker concluída; pronta para PR, bloqueada pela autenticação GitHub inválida. |
| #2 | OPEN | Sem atualização remota verificável nesta retomada. |
| #3 | OPEN | Sem atualização remota verificável nesta retomada. |
| #4 | OPEN | Sem atualização remota verificável nesta retomada. |
| #5 | OPEN | Sem atualização remota verificável nesta retomada. |
| #6 | OPEN | Sem atualização remota verificável nesta retomada. |
| #7 | OPEN | PR #13 estava OPEN na última consulta, sem checks nem decisão de revisão. Depende de endpoint HTTPS real da AWS; AWS CLI sem credenciais. |
| #8 | OPEN | Depende de credenciais das plataformas para validação. |
| #9 | OPEN | Requer separar/revisar a aba social conforme a última anotação remota. |
| #10 | OPEN | Depende de endpoint HTTPS AWS e credenciais OAuth do X. |
| #11 | OPEN | Sem atualização remota verificável nesta retomada. |
| #12 | OPEN | Sem atualização remota verificável nesta retomada. |

## AWS

Na última inspeção somente leitura, o console mostrava o projeto NewPostDin-v2 em `us-east-1`, sem funções Lambda nem stacks CloudFormation e com o bucket `newpostdin-v2-state-773636830933-8c559d89`. A AWS CLI não tinha credenciais (`aws sts get-caller-identity --region us-east-1` → `NoCredentials`). Nenhum recurso foi criado e nenhum endpoint HTTPS foi validado. Restrições de serviço permanecem as definidas em `AGENTS.md`.

## Bloqueios e próximos passos

1. Reautenticar GitHub com `gh auth login -h github.com`; então consultar issues/PRs, publicar a atualização da branch e abrir PR da #1.
2. Confirmar checks e revisão do PR #13 e providenciar credenciais AWS antes de qualquer trabalho dependente de AWS/OAuth.
3. `.aws-build/` e `.pytest-issue1-block1*/` são agora ignorados por serem artefatos locais gerados; o conteúdo foi preservado. `HANDOFF_CODEX_VSCODE.md` permanece intocado e não rastreado.
