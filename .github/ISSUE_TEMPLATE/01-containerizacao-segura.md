---
name: "01 — Containerização segura com Docker"
about: "Empacotar a aplicação em containers isolados e reprodutíveis."
title: "[DevOps] Containerização segura da aplicação com Docker"
labels: enhancement, devops, security
---

## Descrição

Empacotar o NewPosDin (FastAPI + SQLite + worker de polling do Telegram) em containers isolados para garantir portabilidade e reprodutibilidade, sem risco de vazamento de chaves de acesso ou dados locais no repositório GitHub.

## Critérios de aceite

- [ ] Criar `Dockerfile` otimizado (`python:3.11-slim` ou `3.12-slim`) executando com usuário não-root.
- [ ] Criar `docker-compose.yml` com volumes persistentes mapeados para o banco SQLite (`/app/data`) e arquivos de configuração (`/app/config/editorial_voz.md`).
- [ ] Configurar injeção de segredos exclusivamente via arquivo `.env` local (`env_file: .env`), sem nenhuma API key ou token hardcoded no `Dockerfile` ou `docker-compose.yml`.
- [ ] Criar `.env.example` documentando as variáveis necessárias com valores vazios.
- [ ] Garantir que `.env`, `*.db`, `*.sqlite`, `*.sqlite3` e logs estejam bloqueados tanto no `.gitignore` quanto no `.dockerignore`.
- [ ] Validar que o dashboard FastAPI e o loop de polling do Telegram iniciam juntos sem processos duplicados ou conflito `409`.
