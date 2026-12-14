---
name: "02 — Ranking e pontuação de viralidade"
about: "Priorizar notícias técnicas por relevância e potencial de engajamento."
title: "[Feature] Motor de Ranking e Pontuação de Viralidade de Notícias"
labels: enhancement, feature, core
---

## Descrição

Substituir a fila puramente cronológica por um sistema de pontuação (`viral_score`) que identifique e priorize notícias técnicas com maior potencial de engajamento e interesse da comunidade antes da geração de texto via Gemini.

## Critérios de aceite

- [ ] Implementar camada de enriquecimento de metadados de engajamento cruzando manchetes/URLs das fontes confiáveis com sinais externos gratuitos (ex: Hacker News API, Reddit JSON feeds de subreddits técnicos como `r/cybersecurity` e `r/netsec`, sem usar posts do Reddit como fonte primária de texto).
- [ ] Criar função `calculate_viral_score(article)` combinando decaimento temporal (recência), peso por palavras-chave estratégicas de Segurança da Informação e prova social externa.
- [ ] Persistir o `viral_score` no SQLite e exibir o ranking ordenado na aba de curadoria do dashboard web.
- [ ] Enviar ao Telegram apenas o Top N notícias do ciclo com a indicação da pontuação de relevância no card de revisão.
