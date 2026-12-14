---
name: "04 — Normalização de URLs e deduplicação"
about: "Evitar feeds duplicados e reprocessamento de notícias repetidas."
title: "[Data Quality] Normalização de URLs, Deduplicação de Fontes e Higiene de Feeds"
labels: bug, enhancement, data-quality
---

## Descrição

Impedir o cadastro duplicado de feeds RSS/Atom no banco de dados (como ocorreu com `https://darkreading.com/rss.xml` e `https://www.darkreading.com/rss.xml` em tags diferentes) e evitar o reprocessamento de notícias repetidas.

## Critérios de aceite

- [ ] Criar função `normalize_feed_url(url)` no backend FastAPI para padronizar URLs antes de salvar/validar (lowercase, remoção de `www.`, remoção de barra final `/` e parâmetros de rastreamento).
- [ ] Adicionar constraint `UNIQUE` na coluna da URL normalizada no SQLite e retornar erro `409 Conflict` amigável no dashboard em caso de tentativa de duplicação.
- [ ] Implementar deduplicação de artigos coletados via URL canônica (sem `utm_*`) ou hash do título normalizado para não gastar tokens do Gemini com a mesma notícia publicada em dois portais.
- [ ] Padronizar a taxonomia de tags/categorias (unificando `[seginfo]` e `[Cybersecurity]`) e remover feeds descontinuados (como `threatpost.com/feed/`).
