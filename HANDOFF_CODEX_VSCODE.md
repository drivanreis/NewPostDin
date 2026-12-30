# Handoff para Codex no VS Code — NewPostDin

Contexto da última rodada:

- Branch atual: `feat/issue-7-aws-webhook`.
- PR #13 está aberto contra `main`: https://github.com/drivanreis/NewPostDin/pull/13.
- Commits publicados: `10d2a3e`, `bea11b4`, `91ae03b`, `84960bb`.
- Issue #7 recebeu comentário de progresso: https://github.com/drivanreis/NewPostDin/issues/7#issuecomment-7923050233.
- `env falso.txt` foi removido. `git diff --check` passou e o worktree estava limpo.

Pendências concretas:

1. Preparar Python funcional no ambiente desta janela VS Code e executar `python -m pytest -q` (ou o comando da configuração local). O executável em `.venv\Scripts\python.exe` referencia runtime inexistente em `C:\Users\eu\Documents\GitHub\MonitCamV2\.python\python.exe`; `uv run --offline pytest -q` também falhou ao abrir o lock no cache por acesso negado.
2. Conferir checks/revisão e estado atual do PR #13; não fazer merge sem validação e revisão.
3. Separar/revisar as alterações locais de painel de credenciais, pois podem pertencer à #8/#9 e ficaram no mesmo commit da implementação #7. Não declarar #8/#9 concluídas sem confirmar escopo e requisitos.
4. Atualizar os estados remotos das 12 issues após conferir GitHub; os estados das issues exceto #7 não foram verificados nesta rodada.
5. #7: fazer deploy apenas após revisão, na região `us-east-1`, respeitando o template e as restrições AWS do projeto; obter endpoint HTTPS real e testar integração Telegram antes de encerrar.
6. #8: depende de credenciais reais, que não devem ser gravadas no repositório, PR, comentário ou neste handoff.
7. #10: depende de credenciais OAuth do X e endpoint HTTPS AWS real.
8. Só iniciar a próxima issue desbloqueada depois de validar a base e confirmar sua situação remota; criar branch própria da base atualizada, testar cada bloco e commitar incrementalmente.

Este arquivo é um handoff local para continuação no Codex do VS Code; não marca issues como concluídas nem altera o PR.

Verificação adicional em 2026-12-21: branch `feat/issue-7-aws-webhook` sincronizada com `origin`; `git diff --check` passou. `python -m pytest -q` falhou antes do pytest iniciar porque o launcher não conseguiu acessar o arquivo `python.exe`. `env falso.txt` não existe nem está versionado; a busca por padrões comuns de segredos não encontrou correspondências fora de `.env`. GitHub segue inacessível nesta sessão: token `gh` inválido e conexão HTTPS bloqueada. Comando de autenticação quando rede estiver disponível: `gh auth login -h github.com`. O handoff permanece local para abertura manual no Explorer do VS Code.

## Continuação — estado atualizado

- Ambiente Python recriado com CPython 3.12.16; testes passaram: 20 passed, 1 warning.
- PR #13 continua OPEN sem checks/revisão. Issues #1–#12 estão todas OPEN.
- AWS Console autenticado, mas `aws sts get-caller-identity --region us-east-1` retorna `NoCredentials`. Inventário de leitura: zero Lambda, zero CloudFormation stacks, um bucket de estado já existente. Não houve deploy nem recurso criado.
- Próxima issue independente escolhida: #1. Confirmar branch própria a partir de `origin/main` e testar em blocos pequenos.

## Estado da fila após início da issue #1

- Branch atual: `feat/issue-1-docker`, baseada em `origin/main` (`2545866`).
- Commit #1: `5ac93e0`; suíte 17 passou; validação estática passou. Docker não está instalado, então falta build/teste real do container.
- Todas as 12 issues estavam OPEN na última consulta. PR #13 está OPEN, sem checks/revisão. AWS em `us-east-1`: zero Lambda/stacks, um bucket de estado existente; CLI sem credenciais e sem deploy/endpoint.

## Revalidação em 2026-12-22

- Branch atual `feat/issue-7-aws-webhook`, HEAD `9c7d97a`, sincronizada com origin; PR #13 segue aberto. GitHub Pages é público, HTTPS obrigatório, source `feat/issue-7-aws-webhook:/`; último build observado concluiu com sucesso no `9c7d97a`.
- URL canônica: `https://drivanreis.github.io/NewPostDin/` (maiúsculas em `NewPostDin`). Hoje a página pública responde HTTP 200 com o redirecionador antigo; o portal visual local está em `index.html` + `assets/login.css` e precisa de push/build para aparecer.
- AWS default profile region lido de `.aws/config`: `us-east-1`. AWS MCP confirmou `NewPostDin-v2` `CREATE_COMPLETE`, oito recursos completos, Lambda ativa e `/login` HTTP 200. `/` responde 303. Nenhum webhook ou pipeline foi acionado. O console estava manualmente selecionado em `us-east-2`, sem stacks nessa região.
- Docker Desktop/Engine 29.10.2 ativos; build da imagem `newpostdin-newpostdin:latest` concluiu. Nenhum container iniciado; `docker-compose.yml` executa o pipeline como comando padrão.
- Suíte `pytest`: 29 passed usando `--basetemp=.pytest-run-codex -p no:cacheprovider`; o comando padrão falha porque o sandbox bloqueia `%TEMP%`.
- Popup `rdclientax.dll`: Windows 10 Pro 22H2 build 19045.3803; WSLg/MSRDC 1.0.79/1.2.7214; DLL existe e `GetTempPath2W` está ausente. Windows Update oferece KB5066791; tentativa via WUA foi recusada por falta de elevação (`0x80240044`). Instalar como administrador e reiniciar depois do filme; não copiar DLLs nem alterar registro.
- No momento da anotação, só `index.html` e `assets/login.css` estavam staged para publicar o portal. `AGENTS.md` e este handoff são alterações locais separadas; não incluí-los no commit do portal.
