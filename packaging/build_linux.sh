#!/usr/bin/env bash
# Empacota o Bookmark-to-Memory como executável desktop único para Linux
# contendo a API local, o tray icon, a GUI de configuração e a extensão embutida.
#
# Pré-requisitos no host Linux de build:
#   - Python 3.11+ com pacote python3-tk instalado (ex.: sudo apt install python3-tk)
#   - Dependências do projeto: pip install -e ".[desktop]" pyinstaller
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

PYTHON_BIN="${PYTHON_BIN:-.venv/bin/python}"
if [[ ! -x "$PYTHON_BIN" ]]; then
  PYTHON_BIN="$(command -v python3)"
fi

echo "==> Verificando PyInstaller em $PYTHON_BIN..."
if ! "$PYTHON_BIN" -m PyInstaller --version >/dev/null 2>&1; then
  echo "Instalando pyinstaller..."
  "$PYTHON_BIN" -m pip install --upgrade pyinstaller
fi

echo "==> Gerando executável Linux (dist/Bookmark_to_memory)..."
"$PYTHON_BIN" -m PyInstaller \
  --noconfirm \
  --clean \
  --onefile \
  --windowed \
  --name "Bookmark_to_memory" \
  --paths "src" \
  --add-data "extension:extension" \
  --collect-data "trafilatura" \
  --collect-data "certifi" \
  --hidden-import "uvicorn.logging" \
  --hidden-import "uvicorn.loops.auto" \
  --hidden-import "uvicorn.protocols.http.auto" \
  --hidden-import "uvicorn.protocols.websockets.auto" \
  --hidden-import "uvicorn.lifespan.on" \
  --hidden-import "pystray._xorg" \
  --hidden-import "pystray._gtk" \
  --hidden-import "pystray._appindicator" \
  --hidden-import "PIL._tkinter_finder" \
  packaging/desktop_entry.py

echo ""
echo "Build concluído com sucesso:"
echo "  $ROOT_DIR/dist/Bookmark_to_memory"
echo "Execute com '--show' na primeira vez para abrir a tela de configuração:"
echo "  ./dist/Bookmark_to_memory --show"
