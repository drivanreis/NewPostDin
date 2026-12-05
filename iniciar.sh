#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

PYTHON_BIN="${PYTHON_BIN:-python3}"
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "[ERRO] Python 3 nao encontrado." >&2
  exit 1
fi

if [ ! -x ".venv/bin/python" ]; then
  echo "[1/3] Criando ambiente virtual .venv..."
  "$PYTHON_BIN" -m venv .venv
fi

echo "[2/3] Verificando dependencias..."
.venv/bin/python -m pip install --quiet -r requirements.txt

if [ ! -f ".env" ] && [ -f ".env.example" ]; then
  cp ".env.example" ".env"
  echo "[INFO] Arquivo .env criado a partir de .env.example."
fi

echo "[3/3] Iniciando painel web em http://127.0.0.1:8000 ..."
exec .venv/bin/python -m src.web.app
