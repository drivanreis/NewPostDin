---
name: "03 — Publicação multi-plataforma"
about: "Desacoplar publicadores e adaptar conteúdo para diferentes redes."
title: "[Architecture] Arquitetura Multi-Plataforma de Publicação (Publisher Strategy)"
labels: enhancement, feature, architecture
---

## Descrição

Desacoplar a integração atual do LinkedIn utilizando o padrão Strategy/Adapter para permitir a adaptação de formato e publicação simultânea em outras redes estratégicas para networking técnico (como Bluesky, X ou Dev.to).

## Critérios de aceite

- [ ] Refatorar o publicador do LinkedIn para implementar uma interface abstrata `BasePublisher` (métodos `format_content()` e `publish()`).
- [ ] Atualizar o prompt estruturado do Gemini para gerar variações adaptadas por canal em JSON (`linkedin` com narrativa em 3 atos; `short_social` até 280/300 caracteres para Bluesky/X; e opcionalmente `article_summary` em Markdown para Dev.to).
- [ ] Implementar pelo menos um novo conector adicional (`BlueskyPublisher` via `atproto` ou `XPublisher`).
- [ ] Atualizar os botões inline do Telegram para permitir aprovação granular (ex: `[Aprovar Tudo]`, `[Só LinkedIn]`, `[Descartar]`) mantendo o recibo curto de uma linha após o clique e registrando o status por rede no SQLite.
