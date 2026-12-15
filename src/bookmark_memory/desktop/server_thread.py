"""Execução em segundo plano do servidor FastAPI/Uvicorn dentro do app desktop."""

from __future__ import annotations

import threading
import time
from pathlib import Path

import uvicorn

from bookmark_memory.api.app import create_app


class LocalServerThread:
    """Controla uma instância do servidor HTTP local em uma thread daemon."""

    def __init__(
        self,
        data_dir: Path,
        *,
        host: str = "127.0.0.1",
        port: int = 8765,
        allow_lan: bool = False,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.host = host
        self.port = port
        self.allow_lan = allow_lan
        self._server: uvicorn.Server | None = None
        self._thread: threading.Thread | None = None
        self._error: Exception | None = None

    @property
    def is_running(self) -> bool:
        return (
            self._thread is not None
            and self._thread.is_alive()
            and self._server is not None
            and bool(getattr(self._server, "started", False))
        )

    @property
    def last_error(self) -> Exception | None:
        return self._error

    def start(self, *, wait_seconds: float = 5.0) -> bool:
        """Inicia o servidor Uvicorn em segundo plano e aguarda ficar pronto."""
        if self.is_running:
            return True

        self._error = None
        app = create_app(self.data_dir, allow_lan=self.allow_lan)
        config = uvicorn.Config(
            app=app,
            host=self.host,
            port=self.port,
            log_level="warning",
            log_config=None,
            access_log=False,
        )
        server = uvicorn.Server(config)
        # Em thread secundária, desabilita handlers de sinal do uvicorn
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
        self._server = server

        def _run() -> None:
            try:
                server.run()
            except Exception as exc:  # pragma: no cover - erro inesperado de socket
                self._error = exc

        self._thread = threading.Thread(target=_run, name="b2m-local-api", daemon=True)
        self._thread.start()

        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if self._error is not None:
                return False
            if getattr(server, "started", False):
                return True
            time.sleep(0.05)
        return self.is_running

    def stop(self, *, wait_seconds: float = 5.0) -> None:
        """Encerra o servidor Uvicorn de forma limpa."""
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=wait_seconds)
        self._server = None
        self._thread = None

    def restart(
        self,
        *,
        host: str | None = None,
        port: int | None = None,
        allow_lan: bool | None = None,
    ) -> bool:
        """Reinicia o servidor aplicando novas configurações de rede."""
        self.stop()
        if host is not None:
            self.host = host
        if port is not None:
            self.port = port
        if allow_lan is not None:
            self.allow_lan = allow_lan
        return self.start()
