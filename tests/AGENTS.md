# AGENTS.md - NewPostDin

## Stack & Arquitetura
- Backend: Python 3.11+, FastAPI, SQLite, Gemini API, Telegram Bot (polling/inline buttons).
- Objetivo: Curadoria automatizada de notícias técnicas (Cibersegurança/TI) e publicação multi-rede.

## Mapa de Arquivos (Vá direto ao alvo, não faça varredura geral)
- `app/main.py` (ou arquivo principal FastAPI/dashboard): Rotas web, validação e UI.
- `app/database.py`: Schema SQLite, queries e persistência.
- `app/services/rss.py`: Coleta, parsing e filtro de feeds.
- `app/services/gemini.py`: Geração de conteúdo estruturado.
- `app/services/telegram.py`: Envio de cards e callbacks dos botões inline.
- `app/services/linkedin.py` (e futuros publishers): Publicação nas redes.
- `.github/ISSUE_TEMPLATE/`: Especificações detalhadas das Issues #1 a #4.

## Regras Invioláveis
1. NUNCA sobrescrever ou resetar `config/editorial_voz.md`, `config/feeds.yaml` e `config/filters.yaml` (possuem ajustes manuais locais).
2. NUNCA expor chaves/tokens no código ou em arquivos versionados; usar apenas `.env`.
3. Trabalhar sempre em uma branch dedicada para a Issue solicitada.