"""Content-Addressed Store (CAS) imutável em disco para snapshots (PROJECT.md §10)."""

from __future__ import annotations

import gzip
import hashlib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path


class SnapshotIntegrityError(RuntimeError):
    """Erro disparado quando o conteúdo lido do CAS não corresponde ao SHA-256 esperado."""


@dataclass(frozen=True, slots=True)
class StoredBlob:
    """Metadados de um blob imutável salvo no CAS."""

    sha256: str
    byte_size: int
    compressed_size: int
    compression: str
    relative_path: str
    deduplicated: bool


class ContentAddressedStore:
    """Armazenamento imutável endereçado por SHA-256 com compressão gzip determinística.

    Layout em disco: `<root>/blobs/<sha256[:2]>/<sha256>.gz`.
    Escritas são atômicas (arquivo temporário + `os.replace`) e idempotentes:
    o mesmo conteúdo armazenado duas vezes nunca duplica espaço e nunca sobrescreve.
    """

    COMPRESSION = "gzip"

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)
        self.blobs_dir = self.root_dir / "blobs"
        self.blobs_dir.mkdir(parents=True, exist_ok=True)

    def _validate_sha256(self, sha256: str) -> str:
        normalized = sha256.lower()
        if len(normalized) != 64 or any(c not in "0123456789abcdef" for c in normalized):
            raise ValueError(f"SHA-256 inválido: {sha256!r}")
        return normalized

    def blob_path(self, sha256: str) -> Path:
        digest = self._validate_sha256(sha256)
        return self.blobs_dir / digest[:2] / f"{digest}.gz"

    def exists(self, sha256: str) -> bool:
        return self.blob_path(sha256).is_file()

    def put(self, content: bytes) -> StoredBlob:
        """Armazena bytes de forma imutável e idempotente, retornando metadados do blob."""
        digest = hashlib.sha256(content).hexdigest()
        target = self.blob_path(digest)
        rel_path = target.relative_to(self.root_dir).as_posix()

        if target.is_file():
            # Verifica integridade do blob existente antes de confirmar deduplicação.
            existing = self.get(digest)
            if existing != content:
                raise SnapshotIntegrityError(
                    f"Colisão ou corrupção detectada no blob existente {digest}."
                )
            return StoredBlob(
                sha256=digest,
                byte_size=len(content),
                compressed_size=target.stat().st_size,
                compression=self.COMPRESSION,
                relative_path=rel_path,
                deduplicated=True,
            )

        target.parent.mkdir(parents=True, exist_ok=True)
        compressed = gzip.compress(content, compresslevel=6, mtime=0)

        fd, tmp_name = tempfile.mkstemp(prefix=".tmp_blob_", dir=target.parent)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(compressed)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_path, target)
        except Exception:
            if tmp_path.exists():
                tmp_path.unlink()
            raise

        return StoredBlob(
            sha256=digest,
            byte_size=len(content),
            compressed_size=len(compressed),
            compression=self.COMPRESSION,
            relative_path=rel_path,
            deduplicated=False,
        )

    def get(self, sha256: str) -> bytes:
        """Lê, descomprime e verifica o SHA-256 do conteúdo armazenado."""
        digest = self._validate_sha256(sha256)
        target = self.blob_path(digest)
        if not target.is_file():
            raise FileNotFoundError(f"Snapshot blob não encontrado para SHA-256 {digest}.")

        raw_compressed = target.read_bytes()
        content = gzip.decompress(raw_compressed)
        actual = hashlib.sha256(content).hexdigest()
        if actual != digest:
            raise SnapshotIntegrityError(
                f"Integridade violada no blob {digest}: hash recalculado foi {actual}."
            )
        return content

    def verify(self, sha256: str) -> bool:
        """Verifica se o blob existe e se o conteúdo bate com o hash esperado."""
        try:
            self.get(sha256)
            return True
        except (FileNotFoundError, SnapshotIntegrityError, OSError, EOFError):
            return False
