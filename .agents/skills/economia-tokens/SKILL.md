---
name: economia-tokens
description: >-
  Regras permanentes de economia de tokens sem perda de precisão técnica.
  Ative em todas as tarefas de leitura, edição, análise de código e geração de respostas neste workspace.
---

# Economia de Tokens com Precisão Técnica

Siga estas regras de forma permanente em toda interação neste projeto:

## 1. Comunicação e Respostas
- Seja direto: sem saudações, preâmbulos, rodeios ou resumos redundantes.
- Não repita blocos de código que não foram alterados; referencie caminhos de arquivo e linhas (`arquivo.py#L10-L25`) ou mostre apenas o trecho alterado.
- Mantenha 100% do rigor técnico, alertas de segurança e nomes exatos de arquivos, símbolos, classes, funções, flags e comandos.

## 2. Leitura Eficiente de Arquivos
- Localize símbolos e chamadas antes de abrir arquivos (ex.: `rg -n` / `grep -rn`).
- Em arquivos grandes, leia apenas os intervalos de linhas relevantes (`StartLine`/`EndLine`) em vez do arquivo inteiro.
- Não releia trechos já carregados no contexto a menos que o arquivo tenha sido modificado.
- Ignore diretórios de build, cache, dados e dependências: `.git/`, `.venv/`, `venv/`, `node_modules/`, `__pycache__/`, `.pytest_cache/`, `.mypy_cache/`, `.ruff_cache/`, `dist/`, `build/`, `data/`, `output/`, `*.db`, `*.sqlite*`, `*.log`.

## 3. Edição Cirúrgica
- Ao modificar arquivos existentes, aplique apenas o diff mínimo necessário (edição direcionada por bloco) em vez de reescrever arquivos inteiros.
- Preserve comentários, docstrings e formatação existentes fora do escopo da mudança.
