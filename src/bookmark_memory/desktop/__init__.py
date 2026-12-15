"""Aplicativo desktop multiplataforma (tray icon, GUI de configuração e extensão embutida)."""

from bookmark_memory.desktop.app import DesktopController, build_tray_icon_image, main
from bookmark_memory.desktop.autostart import is_autostart_enabled, set_autostart
from bookmark_memory.desktop.extension_installer import (
    BrowserInfo,
    DeployedExtensionInfo,
    deploy_bundled_extension,
    detect_installed_browsers,
    locate_bundled_extension,
)
from bookmark_memory.desktop.server_thread import LocalServerThread
from bookmark_memory.desktop.settings import (
    DesktopSettings,
    default_data_dir,
    list_saved_env_keys,
    load_desktop_settings,
    load_local_env,
    save_desktop_settings,
    set_local_env_var,
)

__all__ = [
    "BrowserInfo",
    "DeployedExtensionInfo",
    "DesktopController",
    "DesktopSettings",
    "LocalServerThread",
    "build_tray_icon_image",
    "default_data_dir",
    "deploy_bundled_extension",
    "detect_installed_browsers",
    "is_autostart_enabled",
    "list_saved_env_keys",
    "load_desktop_settings",
    "load_local_env",
    "locate_bundled_extension",
    "main",
    "save_desktop_settings",
    "set_autostart",
    "set_local_env_var",
]
