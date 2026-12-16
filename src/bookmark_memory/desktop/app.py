"""Aplicativo desktop Bookmark-to-Memory: tray icon, GUI de configuração e extensão embutida."""

from __future__ import annotations

import argparse
import os
import signal
import sys
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

from bookmark_memory.ai.config import (
    AIProfileConfig,
    ConfiguredAIRouter,
    load_routing_store,
    set_task_routes,
    upsert_profile,
)
from bookmark_memory.ai.providers import list_available_models
from bookmark_memory.ai.synthesis import synthesize_bookmark
from bookmark_memory.catalog.curation import export_bookmark_markdown, inspect_bookmark
from bookmark_memory.catalog.search import SearchFilters, search_bookmarks
from bookmark_memory.desktop.autostart import is_autostart_enabled, set_autostart
from bookmark_memory.desktop.extension_installer import (
    DeployedExtensionInfo,
    deploy_bundled_extension,
    detect_installed_browsers,
    open_folder_in_file_manager,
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
from bookmark_memory.domain.enums import ProviderTier, SynthesisTargetType
from bookmark_memory.storage.cas import ContentAddressedStore
from bookmark_memory.storage.database import Database
from bookmark_memory.storage.repository import FoundationRepository


class DesktopController:
    """Orquestra servidor local, extensão embutida, .env e configurações do app desktop."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.settings: DesktopSettings = load_desktop_settings(self.data_dir)
        self.server: LocalServerThread | None = None
        self.extension_info: DeployedExtensionInfo | None = None

    def bootstrap(self, *, port: int | None = None, allow_lan: bool | None = None) -> None:
        """Carrega .env, implanta extensão pareada via HMAC e sobe o servidor HTTP local."""
        load_local_env(self.data_dir, inject_os_environ=True)

        changed = False
        if port is not None and port != self.settings.port:
            self.settings.port = port
            changed = True
        if allow_lan is not None and allow_lan != self.settings.allow_lan:
            self.settings.allow_lan = allow_lan
            changed = True
        if changed:
            save_desktop_settings(self.data_dir, self.settings)

        self.extension_info = deploy_bundled_extension(
            self.data_dir,
            service_url=self.settings.local_service_url(),
        )
        self.server = LocalServerThread(
            self.data_dir,
            host=self.settings.effective_bind_host(),
            port=self.settings.port,
            allow_lan=self.settings.allow_lan,
        )
        self.server.start()

    def apply_settings(self, *, port: int, allow_lan: bool, autostart: bool) -> bool:
        """Salva novas preferências, atualiza autostart, reemparelha extensão e reinicia API."""
        self.settings = DesktopSettings(
            host="127.0.0.1",
            port=port,
            allow_lan=allow_lan,
            autostart=autostart,
        )
        save_desktop_settings(self.data_dir, self.settings)
        set_autostart(autostart)
        self.extension_info = deploy_bundled_extension(
            self.data_dir,
            service_url=self.settings.local_service_url(),
        )
        if self.server is None:
            self.server = LocalServerThread(
                self.data_dir,
                host=self.settings.effective_bind_host(),
                port=self.settings.port,
                allow_lan=self.settings.allow_lan,
            )
            return self.server.start()
        return self.server.restart(
            host=self.settings.effective_bind_host(),
            port=self.settings.port,
            allow_lan=self.settings.allow_lan,
        )

    def redeploy_extension(self) -> DeployedExtensionInfo:
        """Reextrai a extensão embutida e grava a chave HMAC compartilhada atual."""
        self.extension_info = deploy_bundled_extension(
            self.data_dir,
            service_url=self.settings.local_service_url(),
        )
        return self.extension_info

    def _open_repo(self) -> FoundationRepository | None:
        db_path = self.data_dir / "memory.db"
        if not db_path.is_file():
            return None
        db = Database(db_path)
        db.migrate()
        cas = ContentAddressedStore(self.data_dir / "cas")
        return FoundationRepository(db, cas)

    def get_db_stats(self) -> dict[str, int]:
        """Consulta contagens básicas na base SQLite local."""
        repo = self._open_repo()
        if repo is None:
            return {
                "bookmarks": 0,
                "snapshots": 0,
                "extractions": 0,
                "syntheses": 0,
                "roteiros": 0,
            }
        counts = repo.get_stats()
        return {
            "bookmarks": counts.get("bookmarks", 0),
            "snapshots": counts.get("snapshots", 0),
            "extractions": counts.get("extractions", 0),
            "syntheses": counts.get("syntheses", 0),
            "roteiros": counts.get("roteiros", 0),
        }

    def list_bookmarks_for_explorer(
        self, query: str = "", *, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Lista favoritos capturados/catalogados para a aba Explorar Memória."""
        repo = self._open_repo()
        if repo is None:
            return []
        clean_q = query.strip()
        hits = search_bookmarks(
            repo,
            SearchFilters(
                query=clean_q or None,
                deduplicate_groups=False,
                limit=limit,
            ),
        )
        if not hits and clean_q:
            # Fallback para favoritos recém-sincronizados ainda não indexados no FTS5
            all_hits = search_bookmarks(
                repo,
                SearchFilters(query=None, deduplicate_groups=False, limit=limit * 3),
            )
            needle = clean_q.lower()
            hits = [
                h
                for h in all_hits
                if needle in (h.title or "").lower()
                or needle in (h.normalized_url or "").lower()
                or any(needle in t.lower() for t in h.topics)
            ][:limit]
        return [
            {
                "bookmark_id": h.bookmark_id,
                "title": h.title or h.normalized_url,
                "normalized_url": h.normalized_url,
                "capture_status": h.capture_status,
                "privacy_class": h.privacy_class,
                "topics": list(h.topics),
            }
            for h in hits
        ]

    def get_bookmark_detail(self, bookmark_id: str) -> dict[str, Any]:
        """Carrega dossiê completo (texto extraído, síntese IA, tópicos e avaliação humana)."""
        repo = self._open_repo()
        if repo is None:
            raise KeyError("Base SQLite ainda não inicializada.")
        dossier = inspect_bookmark(repo, bookmark_id)
        syntheses = repo.list_syntheses(SynthesisTargetType.BOOKMARK, bookmark_id)
        latest_synth = syntheses[-1] if syntheses else None
        title = (
            (dossier.latest_extraction or {}).get("title")
            or (dossier.source_refs[0]["title"] if dossier.source_refs else None)
            or dossier.normalized_url
        )
        return {
            "bookmark_id": dossier.bookmark_id,
            "title": str(title),
            "normalized_url": dossier.normalized_url,
            "original_url": dossier.original_url,
            "capture_status": dossier.capture_status.value,
            "privacy_class": dossier.privacy_class.value,
            "topics": [t.get("slug") or t.get("name") for t in dossier.topics],
            "user_evaluation": dossier.user_evaluation,
            "latest_extraction": dossier.latest_extraction,
            "latest_synthesis": latest_synth,
            "synthesis_count": dossier.synthesis_count,
            "snapshot_count": len(dossier.snapshots),
        }

    def synthesize_bookmark_by_id(self, bookmark_id: str) -> Any:
        """Executa síntese operacional via perfil `synthesis` configurado no roteamento."""
        repo = self._open_repo()
        if repo is None:
            raise KeyError("Base SQLite ainda não inicializada.")
        load_local_env(self.data_dir, inject_os_environ=True)
        store = load_routing_store(self.data_dir)
        with ConfiguredAIRouter(store) as router:
            return synthesize_bookmark(repo, router, bookmark_id)

    def export_single_markdown(self, bookmark_id: str, output_dir: Path | None = None) -> Path:
        """Exporta um favorito específico em Markdown compatível com Obsidian."""
        repo = self._open_repo()
        if repo is None:
            raise KeyError("Base SQLite ainda não inicializada.")
        target = Path(output_dir) if output_dir else (self.data_dir / "markdown_mirror")
        return export_bookmark_markdown(repo, bookmark_id, target)

    def export_all_markdown(self, output_dir: Path | None = None) -> tuple[Path, int]:
        """Exporta todos os favoritos da base para arquivos Markdown (espelho Obsidian)."""
        target = Path(output_dir) if output_dir else (self.data_dir / "markdown_mirror")
        target.mkdir(parents=True, exist_ok=True)
        repo = self._open_repo()
        if repo is None:
            return target, 0
        with repo.db.transaction() as conn:
            rows = conn.execute("SELECT id FROM bookmarks ORDER BY updated_at DESC").fetchall()
        exported = 0
        for row in rows:
            export_bookmark_markdown(repo, str(row["id"]), target)
            exported += 1
        return target, exported

    def shutdown(self) -> None:
        """Encerra o servidor local com segurança."""
        if self.server is not None:
            self.server.stop()


def build_tray_icon_image(size: int = 64) -> Any:
    """Desenha o ícone Bookmark-to-Memory em memória (sem depender de arquivo externo)."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Fundo arredondado escuro (#0f172a) com borda ciano (#38bdf8)
    margin = 4
    draw.rounded_rectangle(
        [margin, margin, size - margin, size - margin],
        radius=14,
        fill=(15, 23, 42, 255),
        outline=(56, 189, 248, 255),
        width=3,
    )
    # Fita de bookmark central (#38bdf8)
    ribbon = [
        (size * 0.30, size * 0.22),
        (size * 0.70, size * 0.22),
        (size * 0.70, size * 0.78),
        (size * 0.50, size * 0.64),
        (size * 0.30, size * 0.78),
    ]
    draw.polygon(ribbon, fill=(56, 189, 248, 255))
    # Ponto de brilho (#f8fafc)
    draw.ellipse(
        [size * 0.44, size * 0.34, size * 0.56, size * 0.46],
        fill=(248, 250, 252, 255),
    )
    return img


def _run_headless_loop(controller: DesktopController) -> int:
    """Fallback quando executado em ambiente sem display gráfico ou sem tkinter."""
    ext_dir = controller.extension_info.target_dir if controller.extension_info else ""
    print(f"[Bookmark-to-Memory] Serviço rodando em {controller.settings.local_service_url()}")
    print(f"[Bookmark-to-Memory] Extensão embutida extraída em: {ext_dir}")
    print("[Bookmark-to-Memory] Pressione Ctrl+C para encerrar.")
    stop_event = threading.Event()

    def _handle_sig(_signum: int, _frame: Any) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_sig)
    signal.signal(signal.SIGTERM, _handle_sig)
    try:
        while not stop_event.is_set():
            time.sleep(0.3)
    finally:
        controller.shutdown()
    return 0


def run_desktop_ui(controller: DesktopController, *, show_on_start: bool = False) -> int:
    """Executa o app minimizado no tray icon com janela de configuração em Tkinter."""
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk

        import pystray
    except Exception as exc:
        print(
            f"[Bookmark-to-Memory] Interface gráfica indisponível ({exc}). "
            "Mantendo serviço em modo segundo plano."
        )
        return _run_headless_loop(controller)

    root = tk.Tk()
    root.title("Bookmark-to-Memory — Configurações")
    root.geometry("800x600")
    root.minsize(700, 520)
    root.configure(bg="#0f172a")

    style = ttk.Style(root)
    if "clam" in style.theme_names():
        style.theme_use("clam")
    style.configure("TFrame", background="#0f172a")
    style.configure("Card.TFrame", background="#1e293b")
    style.configure("TLabel", background="#0f172a", foreground="#e2e8f0", font=("Segoe UI", 10))
    style.configure(
        "Title.TLabel", background="#0f172a", foreground="#f8fafc", font=("Segoe UI", 13, "bold")
    )
    style.configure(
        "Muted.TLabel", background="#0f172a", foreground="#94a3b8", font=("Segoe UI", 9)
    )
    style.configure("TCheckbutton", background="#0f172a", foreground="#e2e8f0")
    style.configure("TNotebook", background="#0f172a", borderwidth=0)
    style.configure("TNotebook.Tab", padding=(12, 6), font=("Segoe UI", 9, "bold"))

    # Cabeçalho
    header = ttk.Frame(root, padding=(16, 12, 16, 6))
    header.pack(fill="x")
    ttk.Label(header, text="Bookmark-to-Memory", style="Title.TLabel").pack(side="left")
    status_var = tk.StringVar(value="● Serviço ativo")
    status_lbl = ttk.Label(header, textvariable=status_var, foreground="#34d399")
    status_lbl.pack(side="right")

    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True, padx=14, pady=(4, 12))

    # --- Aba 1: Serviço & Extensão ---
    tab_service = ttk.Frame(notebook, padding=14)
    notebook.add(tab_service, text="Serviço & Extensão")

    port_var = tk.StringVar(value=str(controller.settings.port))
    lan_var = tk.BooleanVar(value=controller.settings.allow_lan)
    autostart_var = tk.BooleanVar(value=controller.settings.autostart or is_autostart_enabled())

    net_row = ttk.Frame(tab_service)
    net_row.pack(fill="x", pady=(0, 8))
    ttk.Label(net_row, text="Porta do serviço local:").pack(side="left")
    ttk.Entry(net_row, textvariable=port_var, width=10).pack(side="left", padx=(8, 16))
    ttk.Checkbutton(
        net_row,
        text="Permitir acesso na LAN (RFC1918)",
        variable=lan_var,
    ).pack(side="left")

    ttk.Checkbutton(
        tab_service,
        text="Iniciar minimizado no tray com o sistema",
        variable=autostart_var,
    ).pack(anchor="w", pady=(0, 10))

    service_msg_var = tk.StringVar(value="")

    def _refresh_status() -> None:
        running = bool(controller.server and controller.server.is_running)
        if running:
            bind = "LAN + localhost" if controller.settings.allow_lan else "localhost"
            status_var.set(f"● Ativo ({bind}:{controller.settings.port})")
            status_lbl.configure(foreground="#34d399")
        else:
            status_var.set("● Parado")
            status_lbl.configure(foreground="#f87171")

    def _save_network() -> None:
        try:
            new_port = int(port_var.get().strip())
            if not (1024 <= new_port <= 65535):
                raise ValueError("Porta deve estar entre 1024 e 65535.")
        except ValueError as err:
            messagebox.showerror("Porta inválida", str(err), parent=root)
            return

        ok = controller.apply_settings(
            port=new_port,
            allow_lan=lan_var.get(),
            autostart=autostart_var.get(),
        )
        _refresh_status()
        _refresh_extension_labels()
        service_msg_var.set(
            "Configurações salvas e serviço reiniciado."
            if ok
            else "Falha ao reiniciar o serviço (verifique se a porta está livre)."
        )

    ttk.Button(tab_service, text="Salvar e Reiniciar Serviço", command=_save_network).pack(
        anchor="w", pady=(0, 6)
    )
    ttk.Label(tab_service, textvariable=service_msg_var, style="Muted.TLabel").pack(
        anchor="w", pady=(0, 12)
    )

    ttk.Separator(tab_service, orient="horizontal").pack(fill="x", pady=8)
    ttk.Label(
        tab_service,
        text="Extensão do Navegador (embutida e pareada automaticamente via HMAC-SHA256)",
        font=("Segoe UI", 10, "bold"),
    ).pack(anchor="w", pady=(4, 6))

    ext_path_var = tk.StringVar(value="")
    hmac_fp_var = tk.StringVar(value="")

    def _refresh_extension_labels() -> None:
        info = controller.extension_info
        if info:
            ext_path_var.set(str(info.target_dir))
            hmac_fp_var.set(
                f"Assinatura HMAC ativa (fingerprint: {info.signing_key_fingerprint}) "
                f"— sem token manual."
            )

    _refresh_extension_labels()

    path_entry = ttk.Entry(tab_service, textvariable=ext_path_var, state="readonly")
    path_entry.pack(fill="x", pady=(0, 4))
    ttk.Label(tab_service, textvariable=hmac_fp_var, style="Muted.TLabel").pack(
        anchor="w", pady=(0, 8)
    )

    ext_btns = ttk.Frame(tab_service)
    ext_btns.pack(fill="x", pady=(0, 8))

    def _open_ext_folder() -> None:
        if controller.extension_info:
            open_folder_in_file_manager(controller.extension_info.target_dir)

    def _copy_ext_path() -> None:
        if controller.extension_info:
            root.clipboard_clear()
            root.clipboard_append(str(controller.extension_info.target_dir))
            service_msg_var.set("Caminho da extensão copiado para a área de transferência.")

    def _redeploy_ext() -> None:
        controller.redeploy_extension()
        _refresh_extension_labels()
        service_msg_var.set("Extensão reextraída e pareada com a chave HMAC atual.")

    ttk.Button(ext_btns, text="Abrir pasta da Extensão", command=_open_ext_folder).pack(
        side="left", padx=(0, 8)
    )
    ttk.Button(ext_btns, text="Copiar caminho", command=_copy_ext_path).pack(
        side="left", padx=(0, 8)
    )
    ttk.Button(ext_btns, text="Reemparelhar (HMAC)", command=_redeploy_ext).pack(side="left")

    browsers = detect_installed_browsers()
    browser_hint = (
        "Navegadores detectados: " + ", ".join(b.name for b in browsers)
        if browsers
        else "Abra chrome://extensions, edge://extensions ou about:debugging no Firefox."
    )
    ttk.Label(
        tab_service,
        text=(
            f"{browser_hint}\n"
            "No navegador: ative o Modo do desenvolvedor → clique em "
            "'Carregar sem compactação' e selecione a pasta acima. "
            "Nenhum token precisa ser colado."
        ),
        style="Muted.TLabel",
        wraplength=590,
        justify="left",
    ).pack(anchor="w", pady=(6, 0))

    # --- Aba 2: Modelos de IA ---
    tab_ai = ttk.Frame(notebook, padding=14)
    notebook.add(tab_ai, text="Modelos de IA")

    ai_msg_var = tk.StringVar(value="")
    catalog_var = tk.StringVar(value="")
    synthesis_var = tk.StringVar(value="")
    roteiro_var = tk.StringVar(value="")

    route_grid = ttk.Frame(tab_ai)
    route_grid.pack(fill="x", pady=(0, 10))
    ttk.Label(route_grid, text="Catálogo / Triagem:").grid(row=0, column=0, sticky="w", pady=3)
    catalog_combo = ttk.Combobox(route_grid, textvariable=catalog_var, state="readonly", width=36)
    catalog_combo.grid(row=0, column=1, sticky="ew", padx=8, pady=3)

    ttk.Label(route_grid, text="Síntese Operacional:").grid(row=1, column=0, sticky="w", pady=3)
    synthesis_combo = ttk.Combobox(
        route_grid, textvariable=synthesis_var, state="readonly", width=36
    )
    synthesis_combo.grid(row=1, column=1, sticky="ew", padx=8, pady=3)

    ttk.Label(route_grid, text="Roteiros:").grid(row=2, column=0, sticky="w", pady=3)
    roteiro_combo = ttk.Combobox(route_grid, textvariable=roteiro_var, state="readonly", width=36)
    roteiro_combo.grid(row=2, column=1, sticky="ew", padx=8, pady=3)
    route_grid.columnconfigure(1, weight=1)

    def _refresh_ai_combos() -> None:
        store = load_routing_store(controller.data_dir)
        ids = [""] + sorted(store.profiles.keys())
        for combo in (catalog_combo, synthesis_combo, roteiro_combo):
            combo["values"] = ids
        catalog_var.set(store.routing.catalog or "")
        synthesis_var.set(store.routing.synthesis or "")
        roteiro_var.set(store.routing.roteiro or "")

    def _save_routing() -> None:
        try:
            set_task_routes(
                controller.data_dir,
                catalog=catalog_var.get() or None,
                synthesis=synthesis_var.get() or None,
                roteiro=roteiro_var.get() or None,
            )
            ai_msg_var.set("Roteamento de modelos atualizado.")
        except Exception as err:
            messagebox.showerror("Erro ao salvar roteamento", str(err), parent=root)

    ttk.Button(tab_ai, text="Salvar Roteamento", command=_save_routing).pack(
        anchor="w", pady=(0, 10)
    )

    ttk.Separator(tab_ai, orient="horizontal").pack(fill="x", pady=6)
    ttk.Label(
        tab_ai,
        text="Adicionar / Atualizar Perfil de Modelo (chave de API fica apenas no .env local)",
        font=("Segoe UI", 9, "bold"),
    ).pack(anchor="w", pady=(4, 6))

    prof_id_var = tk.StringVar(value="local-fast")
    prof_url_var = tk.StringVar(value="http://127.0.0.1:8082/v1")
    prof_model_var = tk.StringVar(value="qwen3.5-4b")
    prof_env_var = tk.StringVar(value="B2M_AI_API_KEY")
    prof_key_var = tk.StringVar(value="")

    form = ttk.Frame(tab_ai)
    form.pack(fill="x")

    ttk.Label(form, text="ID do perfil:").grid(row=0, column=0, sticky="w", pady=3)
    ttk.Entry(form, textvariable=prof_id_var).grid(
        row=0, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=3
    )

    ttk.Label(form, text="Base URL (OpenAI-compat):").grid(row=1, column=0, sticky="w", pady=3)
    ttk.Entry(form, textvariable=prof_url_var).grid(
        row=1, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=3
    )

    ttk.Label(form, text="Variável de API key:").grid(row=2, column=0, sticky="w", pady=3)
    env_combo = ttk.Combobox(form, textvariable=prof_env_var, state="normal")
    env_combo.grid(row=2, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=3)

    ttk.Label(form, text="API key (salva em .env):").grid(row=3, column=0, sticky="w", pady=3)
    api_key_entry = ttk.Entry(form, textvariable=prof_key_var, show="*")
    api_key_entry.grid(row=3, column=1, sticky="ew", padx=(8, 6), pady=3)

    ttk.Label(form, text="Nome do modelo:").grid(row=4, column=0, sticky="w", pady=3)
    model_combo = ttk.Combobox(form, textvariable=prof_model_var, state="normal")
    model_combo.grid(row=4, column=1, sticky="ew", padx=(8, 6), pady=3)

    def _refresh_env_key_combo() -> None:
        saved_keys = list_saved_env_keys(controller.data_dir)
        # Exibe opções selecionáveis quando há chaves salvas no .env (especialmente >1)
        env_combo["values"] = saved_keys
        if saved_keys and prof_env_var.get().strip() not in saved_keys:
            if not prof_env_var.get().strip():
                prof_env_var.set(saved_keys[0])

    def _resolve_current_api_key(env_name: str, typed_key: str) -> str:
        if typed_key:
            return typed_key
        saved_env = load_local_env(controller.data_dir, inject_os_environ=False)
        return saved_env.get(env_name) or os.environ.get(env_name, "")

    def _fetch_models_async(explicit_key: str | None = None, *, prefix_msg: str = "") -> None:
        base_url = prof_url_var.get().strip()
        env_name = prof_env_var.get().strip() or "B2M_AI_API_KEY"
        api_key = (
            explicit_key
            if explicit_key is not None
            else _resolve_current_api_key(env_name, prof_key_var.get().strip())
        )
        if not base_url:
            ai_msg_var.set("Informe a Base URL antes de buscar modelos.")
            return

        fetch_models_btn.configure(state="disabled")
        ai_msg_var.set(f"{prefix_msg}Consultando modelos disponíveis em {base_url}...")

        def _worker() -> None:
            try:
                models = list_available_models(base_url, api_key=api_key, timeout_seconds=10.0)
            except Exception as err:
                err_msg = f"Não foi possível listar modelos em {base_url}: {err}"

                def _on_err() -> None:
                    fetch_models_btn.configure(state="normal")
                    ai_msg_var.set(err_msg)

                root.after(0, _on_err)
                return

            def _on_ok() -> None:
                fetch_models_btn.configure(state="normal")
                model_combo["values"] = models
                if models:
                    if prof_model_var.get().strip() not in models:
                        prof_model_var.set(models[0])
                    ai_msg_var.set(f"{prefix_msg}{len(models)} modelo(s) carregado(s) do servidor.")
                else:
                    ai_msg_var.set(
                        f"{prefix_msg}Servidor respondeu sem modelos listados em /models."
                    )

            root.after(0, _on_ok)

        threading.Thread(target=_worker, name="b2m-fetch-models", daemon=True).start()

    def _on_env_key_selected(_evt: Any = None) -> None:
        env_name = prof_env_var.get().strip()
        if not env_name:
            return
        saved = load_local_env(controller.data_dir, inject_os_environ=False).get(env_name, "")
        if saved:
            suffix = f"••••{saved[-4:]}" if len(saved) >= 4 else "••••"
            _fetch_models_async(
                saved,
                prefix_msg=f"Chave '{env_name}' ({suffix}) selecionada. ",
            )

    env_combo.bind("<<ComboboxSelected>>", _on_env_key_selected)

    def _save_api_key_and_fetch() -> None:
        env_name = prof_env_var.get().strip() or "B2M_AI_API_KEY"
        typed_key = prof_key_var.get().strip()
        if not typed_key:
            ai_msg_var.set("Digite uma API key para gravar em .env (ou clique em Buscar modelos).")
            return
        try:
            set_local_env_var(controller.data_dir, env_name, typed_key)
            prof_key_var.set("")
            _refresh_env_key_combo()
        except Exception as err:
            messagebox.showerror("Erro ao gravar API Key", str(err), parent=root)
            return
        _fetch_models_async(typed_key, prefix_msg=f"API Key '{env_name}' gravada em .env. ")

    save_key_btn = ttk.Button(form, text="Gravar API Key", command=_save_api_key_and_fetch)
    save_key_btn.grid(row=3, column=2, sticky="ew", pady=3)
    api_key_entry.bind("<Return>", lambda _evt: _save_api_key_and_fetch())

    fetch_models_btn = ttk.Button(form, text="Buscar modelos", command=_fetch_models_async)
    fetch_models_btn.grid(row=4, column=2, sticky="ew", pady=3)
    form.columnconfigure(1, weight=1)
    _refresh_env_key_combo()

    def _save_profile() -> None:
        try:
            env_name = prof_env_var.get().strip() or "B2M_AI_API_KEY"
            typed_key = prof_key_var.get().strip()
            if typed_key:
                set_local_env_var(controller.data_dir, env_name, typed_key)
                prof_key_var.set("")
                _refresh_env_key_combo()
            profile = AIProfileConfig(
                id=prof_id_var.get().strip(),
                provider_name="llama.cpp",
                tier=ProviderTier.LOCAL,
                base_url=prof_url_var.get().strip(),
                model=prof_model_var.get().strip(),
                api_key_env=env_name,
            )
            upsert_profile(controller.data_dir, profile)
            _refresh_ai_combos()
            if typed_key:
                _fetch_models_async(
                    typed_key, prefix_msg=f"Perfil '{profile.id}' salvo e API Key gravada. "
                )
            else:
                ai_msg_var.set(f"Perfil '{profile.id}' salvo com sucesso.")
        except Exception as err:
            messagebox.showerror("Erro ao salvar perfil", str(err), parent=root)

    ttk.Button(tab_ai, text="Salvar Perfil de IA", command=_save_profile).pack(
        anchor="w", pady=(8, 4)
    )
    ttk.Label(tab_ai, textvariable=ai_msg_var, style="Muted.TLabel").pack(anchor="w")
    _refresh_ai_combos()

    # --- Aba 3: Explorar Memória ---
    tab_explore = ttk.Frame(notebook, padding=12)
    notebook.add(tab_explore, text="Explorar Memória")

    explore_query_var = tk.StringVar(value="")
    explore_msg_var = tk.StringVar(
        value="Selecione um favorito à esquerda para ler o conteúdo extraído."
    )
    explore_items_cache: list[dict[str, Any]] = []
    selected_bookmark_state: dict[str, str | None] = {"id": None, "url": None}

    search_bar = ttk.Frame(tab_explore)
    search_bar.pack(fill="x", pady=(0, 8))
    search_entry = ttk.Entry(search_bar, textvariable=explore_query_var)
    search_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

    split_frame = ttk.Frame(tab_explore)
    split_frame.pack(fill="both", expand=True)

    left_pane = ttk.Frame(split_frame, width=260)
    left_pane.pack(side="left", fill="y", padx=(0, 10))
    left_pane.pack_propagate(False)

    bm_listbox = tk.Listbox(
        left_pane,
        bg="#1e293b",
        fg="#f8fafc",
        selectbackground="#0284c7",
        selectforeground="#ffffff",
        borderwidth=0,
        highlightthickness=1,
        highlightbackground="#334155",
        font=("Segoe UI", 9),
    )
    bm_scroll = ttk.Scrollbar(left_pane, orient="vertical", command=bm_listbox.yview)
    bm_listbox.configure(yscrollcommand=bm_scroll.set)
    bm_listbox.pack(side="left", fill="both", expand=True)
    bm_scroll.pack(side="right", fill="y")

    right_pane = ttk.Frame(split_frame)
    right_pane.pack(side="left", fill="both", expand=True)

    detail_text = tk.Text(
        right_pane,
        wrap="word",
        bg="#1e293b",
        fg="#e2e8f0",
        insertbackground="#e2e8f0",
        borderwidth=0,
        highlightthickness=1,
        highlightbackground="#334155",
        font=("Consolas", 9),
        padx=10,
        pady=8,
    )
    detail_scroll = ttk.Scrollbar(right_pane, orient="vertical", command=detail_text.yview)
    detail_text.configure(yscrollcommand=detail_scroll.set, state="disabled")
    detail_text.pack(side="top", fill="both", expand=True)
    detail_scroll.place(in_=detail_text, relx=1.0, rely=0.0, relheight=1.0, anchor="ne")

    def _set_detail_text(content: str) -> None:
        detail_text.configure(state="normal")
        detail_text.delete("1.0", "end")
        detail_text.insert("1.0", content)
        detail_text.configure(state="disabled")

    def _render_bookmark_detail(bookmark_id: str) -> None:
        try:
            d = controller.get_bookmark_detail(bookmark_id)
        except Exception as err:
            _set_detail_text(f"Erro ao carregar favorito: {err}")
            return
        selected_bookmark_state["id"] = d["bookmark_id"]
        selected_bookmark_state["url"] = d["original_url"] or d["normalized_url"]

        lines: list[str] = [
            f"TÍTULO: {d['title']}",
            f"URL: {d['normalized_url']}",
            f"STATUS: {d['capture_status']} | PRIVACIDADE: {d['privacy_class']} | "
            f"SNAPSHOTS: {d['snapshot_count']} | SÍNTESES: {d['synthesis_count']}",
        ]
        if d["topics"]:
            lines.append(f"TÓPICOS: {', '.join(str(t) for t in d['topics'])}")
        if d["user_evaluation"]:
            ev = d["user_evaluation"]
            lines.append("")
            lines.append("=== AVALIAÇÃO HUMANA ===")
            if ev.get("why_saved"):
                lines.append(f"Por que foi salvo: {ev['why_saved']}")
            if ev.get("confidence_level"):
                lines.append(f"Confiança: {ev['confidence_level']}/5")
            if ev.get("notes"):
                lines.append(f"Notas: {ev['notes']}")

        if d["latest_synthesis"]:
            syn = d["latest_synthesis"]
            lines.append("")
            lines.append(f"=== SÍNTESE DE IA (v{syn.get('version', 1)}) ===")
            if syn.get("summary_markdown"):
                lines.append(str(syn["summary_markdown"]).strip())
            elif syn.get("summary"):
                lines.append(str(syn["summary"]).strip())

        lines.append("")
        lines.append("=== CONTEÚDO EXTRAÍDO ===")
        ext = d["latest_extraction"]
        if ext and ext.get("clean_text"):
            lines.append(str(ext["clean_text"]).strip())
        else:
            lines.append("(Nenhum texto extraído ainda para este favorito.)")

        _set_detail_text("\n".join(lines))

    def _refresh_explorer() -> None:
        explore_items_cache.clear()
        bm_listbox.delete(0, "end")
        items = controller.list_bookmarks_for_explorer(explore_query_var.get(), limit=150)
        explore_items_cache.extend(items)
        for item in items:
            label = f"[{item['capture_status']}] {item['title']}"
            bm_listbox.insert("end", label)
        if items:
            explore_msg_var.set(f"{len(items)} favorito(s) encontrado(s).")
            bm_listbox.selection_set(0)
            _render_bookmark_detail(items[0]["bookmark_id"])
        else:
            selected_bookmark_state["id"] = None
            selected_bookmark_state["url"] = None
            explore_msg_var.set("Nenhum favorito encontrado na base local.")
            _set_detail_text(
                "Nenhum dado extraído ainda.\n\n"
                "Abra a extensão no navegador, selecione uma pasta/URLs e clique em "
                "'Extrair selecionados agora'."
            )

    def _on_select_bookmark(_evt: Any = None) -> None:
        sel = bm_listbox.curselection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(explore_items_cache):
            _render_bookmark_detail(explore_items_cache[idx]["bookmark_id"])

    bm_listbox.bind("<<ListboxSelect>>", _on_select_bookmark)
    search_entry.bind("<Return>", lambda _evt: _refresh_explorer())

    ttk.Button(search_bar, text="Buscar", command=_refresh_explorer).pack(side="left", padx=(0, 6))
    ttk.Button(search_bar, text="Atualizar", command=_refresh_explorer).pack(side="left")

    detail_actions = ttk.Frame(right_pane, padding=(0, 8, 0, 0))
    detail_actions.pack(fill="x")

    def _open_selected_url() -> None:
        url = selected_bookmark_state.get("url")
        if url:
            webbrowser.open(url)

    def _synthesize_selected_async() -> None:
        bm_id = selected_bookmark_state.get("id")
        if not bm_id:
            explore_msg_var.set("Selecione um favorito antes de gerar síntese.")
            return
        synth_btn.configure(state="disabled")
        explore_msg_var.set("Gerando síntese operacional via IA (aguarde)...")

        def _worker() -> None:
            try:
                res = controller.synthesize_bookmark_by_id(bm_id)
            except Exception as err:
                err_txt = f"Falha ao gerar síntese: {err}"

                def _on_err() -> None:
                    synth_btn.configure(state="normal")
                    explore_msg_var.set(err_txt)

                root.after(0, _on_err)
                return

            def _on_ok() -> None:
                synth_btn.configure(state="normal")
                _render_bookmark_detail(bm_id)
                _refresh_stats()
                explore_msg_var.set(
                    f"Síntese v{res.version} gerada "
                    f"({res.grounded_citations}/{res.total_citations} citações verificadas)."
                )

            root.after(0, _on_ok)

        threading.Thread(target=_worker, name="b2m-gui-synth", daemon=True).start()

    def _export_selected_md() -> None:
        bm_id = selected_bookmark_state.get("id")
        if not bm_id:
            return
        try:
            out_dir = Path(
                export_dir_var.get().strip() or str(controller.data_dir / "markdown_mirror")
            )
            md_path = controller.export_single_markdown(bm_id, out_dir)
            explore_msg_var.set(f"Exportado em: {md_path}")
        except Exception as err:
            messagebox.showerror("Erro ao exportar Markdown", str(err), parent=root)

    ttk.Button(detail_actions, text="Abrir URL", command=_open_selected_url).pack(
        side="left", padx=(0, 6)
    )
    synth_btn = ttk.Button(
        detail_actions, text="Gerar Síntese (IA)", command=_synthesize_selected_async
    )
    synth_btn.pack(side="left", padx=(0, 6))
    ttk.Button(detail_actions, text="Exportar este (.md)", command=_export_selected_md).pack(
        side="left"
    )
    ttk.Label(tab_explore, textvariable=explore_msg_var, style="Muted.TLabel").pack(
        anchor="w", pady=(6, 0)
    )

    # --- Aba 4: Base de Dados ---
    tab_db = ttk.Frame(notebook, padding=14)
    notebook.add(tab_db, text="Base de Dados")

    ttk.Label(tab_db, text=f"Diretório de dados: {controller.data_dir}").pack(
        anchor="w", pady=(0, 8)
    )
    stats_var = tk.StringVar(value="")

    def _refresh_stats() -> None:
        stats = controller.get_db_stats()
        stats_var.set(
            f"Favoritos catalogados: {stats['bookmarks']}\n"
            f"Snapshots imutáveis: {stats['snapshots']}\n"
            f"Extrações de conteúdo: {stats['extractions']}\n"
            f"Sínteses de IA: {stats['syntheses']}\n"
            f"Roteiros operacionais: {stats['roteiros']}"
        )

    _refresh_stats()
    ttk.Label(tab_db, textvariable=stats_var, justify="left").pack(anchor="w", pady=(0, 12))

    db_btns = ttk.Frame(tab_db)
    db_btns.pack(anchor="w")
    ttk.Button(db_btns, text="Atualizar Estatísticas", command=_refresh_stats).pack(
        side="left", padx=(0, 8)
    )
    ttk.Button(
        db_btns,
        text="Abrir pasta de dados",
        command=lambda: open_folder_in_file_manager(controller.data_dir),
    ).pack(side="left")

    ttk.Separator(tab_db, orient="horizontal").pack(fill="x", pady=14)
    ttk.Label(
        tab_db,
        text="Exportação Markdown / Obsidian (espelho legível de uma via)",
        font=("Segoe UI", 10, "bold"),
    ).pack(anchor="w", pady=(0, 6))

    export_dir_var = tk.StringVar(value=str(controller.data_dir / "markdown_mirror"))
    export_msg_var = tk.StringVar(value="")

    exp_row = ttk.Frame(tab_db)
    exp_row.pack(fill="x", pady=(0, 8))
    ttk.Entry(exp_row, textvariable=export_dir_var).pack(
        side="left", fill="x", expand=True, padx=(0, 8)
    )

    def _choose_export_dir() -> None:
        chosen = filedialog.askdirectory(
            title="Escolher pasta para exportar Markdown / Obsidian",
            initialdir=export_dir_var.get() or str(controller.data_dir),
            parent=root,
        )
        if chosen:
            export_dir_var.set(chosen)

    ttk.Button(exp_row, text="Escolher pasta...", command=_choose_export_dir).pack(side="left")

    exp_btns = ttk.Frame(tab_db)
    exp_btns.pack(anchor="w")

    def _export_all_md() -> None:
        try:
            out_dir = Path(
                export_dir_var.get().strip() or str(controller.data_dir / "markdown_mirror")
            )
            target, count = controller.export_all_markdown(out_dir)
            export_msg_var.set(f"{count} arquivo(s) .md exportado(s) em {target}")
            if count > 0:
                open_folder_in_file_manager(target)
        except Exception as err:
            messagebox.showerror("Erro ao exportar Markdown", str(err), parent=root)

    ttk.Button(exp_btns, text="Exportar todos (.md)", command=_export_all_md).pack(
        side="left", padx=(0, 8)
    )
    ttk.Button(
        exp_btns,
        text="Abrir pasta exportada",
        command=lambda: open_folder_in_file_manager(
            Path(export_dir_var.get().strip() or str(controller.data_dir / "markdown_mirror"))
        ),
    ).pack(side="left")
    ttk.Label(tab_db, textvariable=export_msg_var, style="Muted.TLabel").pack(
        anchor="w", pady=(8, 0)
    )

    _refresh_explorer()

    # --- Controle da janela + Tray Icon ---
    _refresh_status()

    def _show_window() -> None:
        _refresh_status()
        _refresh_stats()
        _refresh_ai_combos()
        _refresh_env_key_combo()
        _refresh_explorer()
        root.deiconify()
        root.lift()
        root.focus_force()

    def _hide_window() -> None:
        root.withdraw()

    root.protocol("WM_DELETE_WINDOW", _hide_window)
    if not show_on_start:
        root.withdraw()

    tray_icon_holder: dict[str, Any] = {"icon": None}

    def _quit_app() -> None:
        icon = tray_icon_holder.get("icon")
        if icon is not None:
            try:
                icon.stop()
            except Exception:
                pass
        controller.shutdown()
        root.after(0, root.destroy)

    def _on_tray_open(_icon: Any, _item: Any) -> None:
        root.after(0, _show_window)

    def _on_tray_ext(_icon: Any, _item: Any) -> None:
        if controller.extension_info:
            open_folder_in_file_manager(controller.extension_info.target_dir)

    def _on_tray_restart(_icon: Any, _item: Any) -> None:
        if controller.server is not None:
            controller.server.restart()
        root.after(0, _refresh_status)

    def _on_tray_quit(_icon: Any, _item: Any) -> None:
        _quit_app()

    menu = pystray.Menu(
        pystray.MenuItem("Abrir Configurações", _on_tray_open, default=True),
        pystray.MenuItem("Abrir pasta da Extensão", _on_tray_ext),
        pystray.MenuItem("Reiniciar Serviço", _on_tray_restart),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Sair", _on_tray_quit),
    )
    icon = pystray.Icon(
        "bookmark_to_memory",
        build_tray_icon_image(),
        "Bookmark-to-Memory",
        menu,
    )
    tray_icon_holder["icon"] = icon

    tray_thread = threading.Thread(target=icon.run, name="b2m-tray-icon", daemon=True)
    tray_thread.start()

    try:
        root.mainloop()
    finally:
        if tray_icon_holder.get("icon") is not None:
            try:
                tray_icon_holder["icon"].stop()
            except Exception:
                pass
        controller.shutdown()
    return 0


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="b2m-desktop",
        description="Bookmark-to-Memory — App desktop (tray icon + configuração + API local)",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=None,
        help="Diretório de dados locais (padrão do sistema operacional).",
    )
    parser.add_argument(
        "--show",
        action="store_true",
        help="Abre a janela de configuração imediatamente ao iniciar (padrão: minimizado no tray).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Sobrescreve a porta HTTP local.",
    )
    parser.add_argument(
        "--allow-lan",
        action="store_true",
        default=None,
        help="Permite acesso da extensão a partir de IPs privados na LAN (RFC1918).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    data_dir = args.data_dir or default_data_dir()
    controller = DesktopController(data_dir)
    controller.bootstrap(port=args.port, allow_lan=args.allow_lan)
    return run_desktop_ui(controller, show_on_start=args.show)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
