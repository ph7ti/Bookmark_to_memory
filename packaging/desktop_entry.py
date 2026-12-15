"""Ponto de entrada dedicado para o empacotamento PyInstaller do app desktop."""

from __future__ import annotations

import os
import sys

# No Windows com PyInstaller --windowed, sys.stdout e sys.stderr são None.
# Redirecionamos para os.devnull antes de importar bibliotecas que chamam .isatty()/.write().
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

from bookmark_memory.desktop.app import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
