"""Empacotamento e implantação offline da extensão embutida no executável desktop."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from bookmark_memory.api.security import load_or_create_signing_key

INSTALLED_EXTENSION_DIRNAME = "installed_extension"


@dataclass(frozen=True)
class DeployedExtensionInfo:
    """Metadados da extensão implantada localmente e pareada com chave HMAC."""

    target_dir: Path
    signing_key_fingerprint: str
    service_url: str
    files_copied: int


@dataclass(frozen=True)
class BrowserInfo:
    """Navegador detectado no sistema operacional."""

    name: str
    family: str  # "chromium" | "firefox"
    executable: str
    extensions_url: str


def locate_bundled_extension() -> Path:
    """Localiza o diretório `extension/` no bundle PyInstaller ou no repositório."""
    candidates: list[Path] = []

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / "extension")

    # Execução em modo desenvolvimento (src/bookmark_memory/desktop/extension_installer.py)
    candidates.append(Path(__file__).resolve().parents[3] / "extension")
    candidates.append(Path.cwd() / "extension")

    for candidate in candidates:
        if (candidate / "manifest.json").is_file():
            return candidate

    searched = ", ".join(str(p) for p in candidates)
    raise FileNotFoundError(
        f"Diretório 'extension/' embutido não encontrado. Locais verificados: {searched}"
    )


def _render_signing_config_js(*, signing_key: str, service_url: str) -> str:
    paired_at = datetime.now(UTC).isoformat()
    payload = {
        "signingKey": signing_key,
        "defaultServiceUrl": service_url.rstrip("/"),
        "pairedAt": paired_at,
    }
    return (
        "// Gerado automaticamente pelo aplicativo desktop Bookmark-to-Memory.\n"
        "// Mantem o pareamento HMAC-SHA256 sem token manual.\n"
        f"export const B2M_SIGNING_CONFIG = Object.freeze({json.dumps(payload, indent=2)});\n"
    )


def deploy_bundled_extension(
    data_dir: Path,
    *,
    service_url: str = "http://127.0.0.1:8765",
    source_dir: Path | None = None,
    signing_key: str | None = None,
) -> DeployedExtensionInfo:
    """Extrai `extension/` para `<data_dir>/installed_extension` já pareada via HMAC-SHA256."""
    src = source_dir or locate_bundled_extension()
    if not (src / "manifest.json").is_file():
        raise FileNotFoundError(f"manifest.json não encontrado em {src}")

    data_dir.mkdir(parents=True, exist_ok=True)
    key = signing_key or load_or_create_signing_key(data_dir)
    target_dir = data_dir / INSTALLED_EXTENSION_DIRNAME

    if target_dir.exists():
        shutil.rmtree(target_dir)
    shutil.copytree(src, target_dir)

    signing_js = target_dir / "src" / "signing_config.js"
    signing_js.parent.mkdir(parents=True, exist_ok=True)
    signing_js.write_text(
        _render_signing_config_js(signing_key=key, service_url=service_url),
        encoding="utf-8",
    )
    try:
        signing_js.chmod(0o600)
    except OSError:
        pass

    files_copied = sum(1 for item in target_dir.rglob("*") if item.is_file())
    fingerprint = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]

    return DeployedExtensionInfo(
        target_dir=target_dir,
        signing_key_fingerprint=fingerprint,
        service_url=service_url.rstrip("/"),
        files_copied=files_copied,
    )


def detect_installed_browsers() -> list[BrowserInfo]:
    """Detecta navegadores suportados instalados no host (Linux/Windows/macOS)."""
    found: list[BrowserInfo] = []

    if sys.platform == "win32":
        program_files = [
            Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")),
            Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
            Path(os.environ.get("LOCALAPPDATA", "")),
        ]
        win_candidates = [
            (
                "Google Chrome",
                "chromium",
                r"Google\Chrome\Application\chrome.exe",
                "chrome://extensions",
            ),
            (
                "Microsoft Edge",
                "chromium",
                r"Microsoft\Edge\Application\msedge.exe",
                "edge://extensions",
            ),
            (
                "Brave",
                "chromium",
                r"BraveSoftware\Brave-Browser\Application\brave.exe",
                "brave://extensions",
            ),
            (
                "Mozilla Firefox",
                "firefox",
                r"Mozilla Firefox\firefox.exe",
                "about:debugging#/runtime/this-firefox",
            ),
        ]
        for name, family, rel_path, ext_url in win_candidates:
            for root in program_files:
                exe = root / rel_path
                if exe.is_file():
                    found.append(BrowserInfo(name, family, str(exe), ext_url))
                    break
        return found

    linux_candidates = [
        (
            "Google Chrome",
            "chromium",
            ["google-chrome", "google-chrome-stable"],
            "chrome://extensions",
        ),
        ("Chromium", "chromium", ["chromium", "chromium-browser"], "chrome://extensions"),
        ("Brave", "chromium", ["brave-browser", "brave"], "brave://extensions"),
        (
            "Microsoft Edge",
            "chromium",
            ["microsoft-edge", "microsoft-edge-stable"],
            "edge://extensions",
        ),
        ("Mozilla Firefox", "firefox", ["firefox"], "about:debugging#/runtime/this-firefox"),
    ]
    for name, family, binaries, ext_url in linux_candidates:
        for binary in binaries:
            resolved = shutil.which(binary)
            if resolved:
                found.append(BrowserInfo(name, family, resolved, ext_url))
                break
    return found


def open_folder_in_file_manager(folder: Path) -> bool:
    """Abre um diretório no gerenciador de arquivos do sistema operacional."""
    folder = Path(folder)
    if not folder.exists():
        return False
    try:
        if sys.platform == "win32":
            os.startfile(str(folder))  # type: ignore[attr-defined]
            return True
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
            return True
        subprocess.Popen(["xdg-open", str(folder)])
        return True
    except OSError:
        return False
