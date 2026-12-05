#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

DRY_RUN=0
if [ "${1:-}" = "--dry-run" ]; then
  DRY_RUN=1
fi

PYTHON_BIN="${PYTHON_BIN:-python3}"
PROJECT_DIR="$(pwd)"

echo "=================================================="
echo "  NewPostDin - Instalador de 1 Clique (Linux)"
echo "=================================================="
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[DRY-RUN] Modo de simulacao ativo. Nenhuma alteracao sera gravada."
fi

echo "[1/5] Verificando Python..."
if ! command -v "$PYTHON_BIN" >/dev/null 2>&1; then
  echo "[ERRO] Python 3 nao encontrado. Instale python3 e python3-venv." >&2
  exit 1
fi
echo "      Encontrado: $("$PYTHON_BIN" --version 2>&1)"

if [ ! -f "requirements.txt" ]; then
  echo "[ERRO] Arquivo requirements.txt nao encontrado." >&2
  exit 1
fi

echo "[2/5] Preparando ambiente virtual (.venv)..."
if [ "$DRY_RUN" -eq 1 ]; then
  if [ -x ".venv/bin/python" ]; then
    echo "[DRY-RUN] .venv ja existe."
  else
    echo "[DRY-RUN] Criaria .venv com: $PYTHON_BIN -m venv .venv"
  fi
else
  if [ ! -x ".venv/bin/python" ]; then
    "$PYTHON_BIN" -m venv .venv
  else
    echo "      .venv ja existente."
  fi
fi

echo "[3/5] Instalando dependencias de requirements.txt..."
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[DRY-RUN] Executaria: .venv/bin/python -m pip install -r requirements.txt"
else
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -r requirements.txt
fi

echo "[4/5] Verificando arquivo .env..."
if [ -f ".env" ]; then
  echo "      .env ja existe (preservado sem sobrescrever)."
elif [ -f ".env.example" ]; then
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[DRY-RUN] Copiaria .env.example para .env"
  else
    cp ".env.example" ".env"
    chmod 600 ".env"
    echo "      .env criado a partir de .env.example (permissao 600)."
  fi
else
  echo "[AVISO] .env.example nao encontrado. Configure suas chaves no painel web."
fi

echo "[5/5] Configurando lancador e atalho..."
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[DRY-RUN] Aplicaria chmod +x iniciar.sh e criaria atalho .desktop para $PROJECT_DIR/iniciar.sh"
  echo "[DRY-RUN] Validacao concluida com sucesso."
  exit 0
fi

chmod +x "$PROJECT_DIR/iniciar.sh" "$PROJECT_DIR/instalar.sh"

DESKTOP_CONTENT="[Desktop Entry]
Type=Application
Name=NewPostDin
Comment=Painel Editorial Local NewPostDin
Exec=\"$PROJECT_DIR/iniciar.sh\"
Path=$PROJECT_DIR
Terminal=true
Categories=Utility;
"

APP_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$APP_DIR"
printf '%s' "$DESKTOP_CONTENT" > "$APP_DIR/NewPostDin.desktop"
chmod +x "$APP_DIR/NewPostDin.desktop"

if [ -d "$HOME/Desktop" ]; then
  printf '%s' "$DESKTOP_CONTENT" > "$HOME/Desktop/NewPostDin.desktop"
  chmod +x "$HOME/Desktop/NewPostDin.desktop"
  echo "      Atalho criado em: $HOME/Desktop/NewPostDin.desktop"
else
  echo "      Atalho criado em: $APP_DIR/NewPostDin.desktop"
fi

echo ""
echo "Instalacao concluida! Execute ./iniciar.sh ou abra o atalho NewPostDin."
