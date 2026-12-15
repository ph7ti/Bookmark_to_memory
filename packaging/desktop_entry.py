"""Ponto de entrada dedicado para o empacotamento PyInstaller do app desktop."""

from __future__ import annotations

import sys

from bookmark_memory.desktop.app import main

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
