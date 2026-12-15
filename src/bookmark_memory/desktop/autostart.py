"""Gerenciamento multiplataforma de inicialização automática com o sistema (Linux e Windows)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "BookmarkToMemory"
DESKTOP_ENTRY_NAME = "bookmark-to-memory.desktop"


def resolve_launch_command() -> str:
    """Retorna o comando para iniciar o aplicativo desktop minimizado no tray."""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    return f'"{sys.executable}" -m bookmark_memory.desktop.app'


def linux_autostart_file(autostart_dir: Path | None = None) -> Path:
    base = autostart_dir or (
        Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart"
    )
    return base / DESKTOP_ENTRY_NAME


def is_autostart_enabled(*, autostart_dir: Path | None = None) -> bool:
    """Verifica se a inicialização automática está ativa."""
    if sys.platform == "win32":
        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_READ,
            ) as key:
                winreg.QueryValueEx(key, APP_NAME)
                return True
        except OSError:
            return False

    return linux_autostart_file(autostart_dir).is_file()


def set_autostart(
    enabled: bool,
    *,
    command: str | None = None,
    autostart_dir: Path | None = None,
) -> bool:
    """Ativa ou desativa a inicialização automática no login do usuário."""
    exec_cmd = command or resolve_launch_command()

    if sys.platform == "win32":
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            if enabled:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, exec_cmd)
            else:
                try:
                    winreg.DeleteValue(key, APP_NAME)
                except FileNotFoundError:
                    pass
        return enabled

    entry = linux_autostart_file(autostart_dir)
    if enabled:
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text(
            "\n".join(
                [
                    "[Desktop Entry]",
                    "Type=Application",
                    "Version=1.0",
                    "Name=Bookmark-to-Memory",
                    "Comment=Serviço local de memória de favoritos com IA",
                    f"Exec={exec_cmd}",
                    "Terminal=false",
                    "X-GNOME-Autostart-enabled=true",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        return True

    if entry.is_file():
        entry.unlink()
    return False
