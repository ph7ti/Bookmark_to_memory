"""Configurações persistentes do aplicativo desktop e segredos locais (.env)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

SETTINGS_FILENAME = "desktop_settings.yaml"
ENV_FILENAME = ".env"


def default_data_dir() -> Path:
    """Retorna o diretório padrão de dados locais do usuário (Linux/Windows/macOS)."""
    override = os.environ.get("B2M_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()

    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            return Path(local_app_data) / "BookmarkToMemory"
        return Path.home() / "AppData" / "Local" / "BookmarkToMemory"

    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "BookmarkToMemory"

    xdg_data = os.environ.get("XDG_DATA_HOME")
    if xdg_data:
        return Path(xdg_data) / "bookmark-to-memory"
    return Path.home() / ".local" / "share" / "bookmark-to-memory"


class DesktopSettings(BaseModel):
    """Preferências locais do executável desktop (salvas em desktop_settings.yaml)."""

    host: str = Field(default="127.0.0.1", min_length=1)
    port: int = Field(default=8765, ge=1024, le=65535)
    allow_lan: bool = Field(default=False)
    autostart: bool = Field(default=False)

    def effective_bind_host(self) -> str:
        """Bind 0.0.0.0 quando LAN está habilitada; caso contrário 127.0.0.1."""
        return "0.0.0.0" if self.allow_lan else "127.0.0.1"

    def local_service_url(self) -> str:
        """URL local padrão usada pela extensão no mesmo computador."""
        target_host = "127.0.0.1" if self.host in {"0.0.0.0", ""} else self.host
        return f"http://{target_host}:{self.port}"


def settings_file_path(data_dir: Path) -> Path:
    return Path(data_dir) / SETTINGS_FILENAME


def load_desktop_settings(data_dir: Path) -> DesktopSettings:
    path = settings_file_path(data_dir)
    if not path.is_file():
        return DesktopSettings()
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return DesktopSettings.model_validate(raw)


def save_desktop_settings(data_dir: Path, settings: DesktopSettings) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    path = settings_file_path(data_dir)
    path.write_text(
        yaml.safe_dump(settings.model_dump(mode="json"), sort_keys=False, allow_unicode=True),
        encoding="utf-8",
    )
    return path


def env_file_path(data_dir: Path) -> Path:
    return Path(data_dir) / ENV_FILENAME


def load_local_env(data_dir: Path, *, inject_os_environ: bool = True) -> dict[str, str]:
    """Carrega variáveis de `<data_dir>/.env` (chaves de IA locais — nunca vão para a extensão)."""
    path = env_file_path(data_dir)
    loaded: dict[str, str] = {}
    if not path.is_file():
        return loaded

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if not key:
            continue
        loaded[key] = value
        if inject_os_environ and value:
            os.environ[key] = value
    return loaded


def list_saved_env_keys(data_dir: Path) -> list[str]:
    """Retorna os nomes (ordenados) das chaves gravadas em `<data_dir>/.env`."""
    return sorted(load_local_env(data_dir, inject_os_environ=False).keys())


def set_local_env_var(data_dir: Path, key: str, value: str) -> Path:
    """Grava/atualiza uma variável em `<data_dir>/.env` com permissão restrita (0600)."""
    clean_key = key.strip()
    if not clean_key or "=" in clean_key or "\n" in clean_key:
        raise ValueError("Nome de variável de ambiente inválido.")

    data_dir.mkdir(parents=True, exist_ok=True)
    current = load_local_env(data_dir, inject_os_environ=False)
    clean_value = value.strip()
    if clean_value:
        current[clean_key] = clean_value
        os.environ[clean_key] = clean_value
    else:
        current.pop(clean_key, None)
        os.environ.pop(clean_key, None)

    path = env_file_path(data_dir)
    lines = [
        "# Segredos locais do Bookmark-to-Memory (nunca compartilhados com a extensão)",
        *[f"{k}={v}" for k, v in sorted(current.items())],
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return path
