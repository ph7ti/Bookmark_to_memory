"""Exportação de pacote de roteiro para o harness externo (PROJECT.md §10, §17).

Entrega exatamente os três artefatos do contrato:
1. Especificação legível por máquina (`roteiro.v1` em JSON ou YAML).
2. Espelho Markdown legível por humano com o mesmo conteúdo.
3. Índice de fontes e snapshots associados com hashes verificados no CAS.

Snapshots brutos NÃO são exportados por padrão (`include_snapshots=False`), respeitando
a política de retenção pessoal de PROJECT.md §10.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from bookmark_memory.roteiros.review import get_roteiro_spec
from bookmark_memory.storage.repository import FoundationRepository


@dataclass(frozen=True, slots=True)
class ExportedRoteiroBundle:
    roteiro_id: str
    version: int
    content_hash: str
    spec_path: Path
    markdown_path: Path
    sources_index_path: Path
    exported_snapshots: list[Path]


def export_roteiro_bundle(
    repo: FoundationRepository,
    roteiro_id: str,
    output_dir: Path,
    *,
    version: int | None = None,
    fmt: str = "json",
    include_snapshots: bool = False,
) -> ExportedRoteiroBundle:
    """Exporta especificação + Markdown + índice de fontes para consumo pelo harness externo."""
    if fmt not in {"json", "yaml"}:
        raise ValueError("Formato de exportação deve ser 'json' ou 'yaml'.")

    spec, content_hash = get_roteiro_spec(repo, roteiro_id, version=version)
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{spec.roteiro_id}.v{spec.version}"

    # 1. Especificação legível por máquina
    spec_payload = spec.model_dump(mode="json")
    if fmt == "yaml":
        spec_path = output_dir / f"{stem}.roteiro.yaml"
        spec_path.write_text(
            yaml.safe_dump(spec_payload, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
    else:
        spec_path = output_dir / f"{stem}.roteiro.json"
        spec_path.write_text(
            json.dumps(spec_payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    # 2. Espelho Markdown legível por humano
    markdown_path = output_dir / f"{stem}.md"
    markdown_path.write_text(spec.to_markdown(), encoding="utf-8")

    # 3. Índice de fontes e snapshots associados (com verificação de integridade no CAS)
    sources_entries: list[dict[str, Any]] = []
    exported_snapshots: list[Path] = []

    for src in spec.sources:
        cas_verified = repo.cas.verify(src.snapshot_sha256)
        entry: dict[str, Any] = {
            "bookmark_id": src.bookmark_id,
            "url": src.url,
            "snapshot_sha256": src.snapshot_sha256,
            "captured_at": src.captured_at.isoformat(),
            "cas_verified": cas_verified,
            "excerpt_quote": src.excerpt_quote,
        }
        if include_snapshots and cas_verified:
            snap_dir = output_dir / "snapshots"
            snap_dir.mkdir(parents=True, exist_ok=True)
            snap_file = snap_dir / f"{src.snapshot_sha256}.html"
            snap_file.write_bytes(repo.cas.get(src.snapshot_sha256))
            entry["exported_snapshot_file"] = snap_file.relative_to(output_dir).as_posix()
            exported_snapshots.append(snap_file)
        sources_entries.append(entry)

    index_payload = {
        "schema_version": spec.schema_version,
        "roteiro_id": spec.roteiro_id,
        "version": spec.version,
        "content_hash": content_hash,
        "trust_state": spec.trust_state.value,
        "privacy_class": spec.privacy_class.value,
        "spec_file": spec_path.name,
        "markdown_file": markdown_path.name,
        "snapshots_included": include_snapshots,
        "sources": sources_entries,
    }
    sources_index_path = output_dir / f"{stem}.sources.json"
    sources_index_path.write_text(
        json.dumps(index_payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )

    return ExportedRoteiroBundle(
        roteiro_id=spec.roteiro_id,
        version=spec.version,
        content_hash=content_hash,
        spec_path=spec_path,
        markdown_path=markdown_path,
        sources_index_path=sources_index_path,
        exported_snapshots=exported_snapshots,
    )
