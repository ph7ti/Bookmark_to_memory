"""Migrações SQLite versionadas da Fundação (PROJECT.md §8, §10, §13, §14, §16)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Migration:
    version: int
    name: str
    sql: str


MIGRATION_0001_SQL = """
-- Perfis de navegador ou importações HTML (multi-dispositivo / multi-navegador)
CREATE TABLE source_profiles (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('chromium', 'firefox', 'html_import', 'manual')),
    label TEXT NOT NULL,
    machine_id TEXT,
    created_at TEXT NOT NULL
);

-- Grupos de duplicatas (PROJECT.md §11)
CREATE TABLE duplicate_groups (
    id TEXT PRIMARY KEY,
    primary_bookmark_id TEXT,
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Entidade canônica de Favorito (um registro por URL normalizada)
CREATE TABLE bookmarks (
    id TEXT PRIMARY KEY,
    normalized_url TEXT NOT NULL UNIQUE,
    canonical_key TEXT NOT NULL UNIQUE,
    original_url TEXT NOT NULL,
    privacy_class TEXT NOT NULL CHECK (
        privacy_class IN ('publico', 'autenticado', 'interno', 'pessoal')
    ),
    capture_status TEXT NOT NULL CHECK (
        capture_status IN (
            'pendente', 'capturado', 'paywall', 'login', 'apenas_js',
            'bloqueio', 'morta', 'grande_demais', 'nao_capturavel', 'erro_temporario'
        )
    ),
    duplicate_group_id TEXT REFERENCES duplicate_groups(id) ON DELETE SET NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX idx_bookmarks_privacy ON bookmarks(privacy_class);
CREATE INDEX idx_bookmarks_capture_status ON bookmarks(capture_status);
CREATE INDEX idx_bookmarks_dup_group ON bookmarks(duplicate_group_id);

-- Referências de origem por navegador/perfil/importação (PROJECT.md §8, §18)
-- Dois navegadores com a mesma URL convergem para 1 bookmark e 2 source_refs.
CREATE TABLE bookmark_source_refs (
    id TEXT PRIMARY KEY,
    bookmark_id TEXT NOT NULL REFERENCES bookmarks(id) ON DELETE CASCADE,
    source_profile_id TEXT NOT NULL REFERENCES source_profiles(id) ON DELETE CASCADE,
    browser_guid TEXT NOT NULL,
    title TEXT NOT NULL,
    folder_path TEXT NOT NULL DEFAULT '',
    browser_created_at TEXT,
    last_seen_at TEXT NOT NULL,
    removed_at TEXT,
    UNIQUE (source_profile_id, browser_guid)
);

CREATE INDEX idx_source_refs_bookmark ON bookmark_source_refs(bookmark_id);

-- Avaliação humana soberana (PROJECT.md §8, §16) — nunca sobrescrita por IA.
-- source_origin identifica se veio da CLI, extensão ou importação explícita de Obsidian.
CREATE TABLE user_evaluations (
    bookmark_id TEXT PRIMARY KEY REFERENCES bookmarks(id) ON DELETE CASCADE,
    why_saved TEXT NOT NULL DEFAULT '',
    confidence_level INTEGER CHECK (confidence_level IS NULL OR (confidence_level BETWEEN 1 AND 5)),
    still_relevant INTEGER NOT NULL DEFAULT 1 CHECK (still_relevant IN (0, 1)),
    personal_notes TEXT NOT NULL DEFAULT '',
    source_origin TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Snapshots imutáveis (PROJECT.md §10) — payload bruto vive no CAS em disco.
CREATE TABLE snapshots (
    id TEXT PRIMARY KEY,
    bookmark_id TEXT NOT NULL REFERENCES bookmarks(id) ON DELETE CASCADE,
    content_sha256 TEXT NOT NULL,
    content_type TEXT NOT NULL,
    byte_size INTEGER NOT NULL CHECK (byte_size >= 0),
    compressed_size INTEGER NOT NULL CHECK (compressed_size >= 0),
    compression TEXT NOT NULL,
    cas_relative_path TEXT NOT NULL,
    final_url TEXT NOT NULL,
    http_status INTEGER,
    headers_json TEXT NOT NULL DEFAULT '{}',
    capture_method TEXT NOT NULL CHECK (
        capture_method IN ('http_get', 'browser_tab_manual', 'html_import')
    ),
    page_published_at TEXT,
    captured_at TEXT NOT NULL
);

CREATE INDEX idx_snapshots_bookmark ON snapshots(bookmark_id);
CREATE INDEX idx_snapshots_sha256 ON snapshots(content_sha256);

CREATE TRIGGER trg_snapshots_no_update
BEFORE UPDATE ON snapshots
BEGIN
    SELECT RAISE(ABORT, 'Snapshots são imutáveis; crie um novo snapshot em vez de atualizar.');
END;

CREATE TRIGGER trg_snapshots_no_delete
BEFORE DELETE ON snapshots
BEGIN
    SELECT RAISE(ABORT, 'Snapshots são imutáveis e preservam a evidência original.');
END;

-- Extrações derivadas exclusivamente de um snapshot (PROJECT.md §8)
CREATE TABLE extractions (
    id TEXT PRIMARY KEY,
    snapshot_id TEXT NOT NULL REFERENCES snapshots(id) ON DELETE RESTRICT,
    extractor_version TEXT NOT NULL,
    clean_text TEXT NOT NULL,
    text_sha256 TEXT NOT NULL,
    simhash TEXT,
    title TEXT,
    author TEXT,
    published_at TEXT,
    canonical_url TEXT,
    alternate_urls_json TEXT NOT NULL DEFAULT '[]',
    detected_tech_json TEXT NOT NULL DEFAULT '[]',
    word_count INTEGER NOT NULL DEFAULT 0 CHECK (word_count >= 0),
    created_at TEXT NOT NULL
);

CREATE INDEX idx_extractions_snapshot ON extractions(snapshot_id);
CREATE INDEX idx_extractions_text_sha256 ON extractions(text_sha256);

-- Índice FTS5 pronto para a Etapa 3 (busca textual com BM25)
CREATE VIRTUAL TABLE extractions_fts USING fts5(
    extraction_id UNINDEXED,
    bookmark_id UNINDEXED,
    title,
    clean_text,
    detected_tech,
    tokenize = 'unicode61 remove_diacritics 2'
);

-- Proveniência obrigatória e imutável (PROJECT.md §13)
CREATE TABLE provenance_records (
    id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    provider_tier TEXT NOT NULL CHECK (
        provider_tier IN ('local', 'remoto_privado', 'remoto_publico')
    ),
    model TEXT NOT NULL,
    quantization TEXT,
    prompt_version TEXT NOT NULL,
    temperature REAL NOT NULL CHECK (temperature >= 0.0 AND temperature <= 2.0),
    source_hashes_json TEXT NOT NULL,
    privacy_override_json TEXT,
    created_at TEXT NOT NULL
);

CREATE TRIGGER trg_provenance_no_update
BEFORE UPDATE ON provenance_records
BEGIN
    SELECT RAISE(ABORT, 'Registros de proveniência são imutáveis.');
END;

CREATE TRIGGER trg_provenance_no_delete
BEFORE DELETE ON provenance_records
BEGIN
    SELECT RAISE(ABORT, 'Registros de proveniência são imutáveis.');
END;

-- Tópicos curados por humano ou propostos por IA
CREATE TABLE topics (
    id TEXT PRIMARY KEY,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    curated_by_human INTEGER NOT NULL DEFAULT 0 CHECK (curated_by_human IN (0, 1)),
    created_at TEXT NOT NULL
);

CREATE TABLE bookmark_topics (
    bookmark_id TEXT NOT NULL REFERENCES bookmarks(id) ON DELETE CASCADE,
    topic_id TEXT NOT NULL REFERENCES topics(id) ON DELETE CASCADE,
    assigned_by TEXT NOT NULL CHECK (assigned_by IN ('human', 'ai')),
    confidence REAL CHECK (confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)),
    provenance_id TEXT REFERENCES provenance_records(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (bookmark_id, topic_id)
);

-- Sínteses versionadas (PROJECT.md §13) — nunca sobrescritas
CREATE TABLE syntheses (
    id TEXT PRIMARY KEY,
    target_type TEXT NOT NULL CHECK (target_type IN ('bookmark', 'duplicate_group', 'topic')),
    target_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1),
    trust_state TEXT NOT NULL CHECK (
        trust_state IN ('bruto', 'sintetizado', 'revisado', 'validado_em_execucao', 'obsoleto')
    ),
    summary_md TEXT NOT NULL,
    relations_json TEXT NOT NULL DEFAULT '[]',
    citations_json TEXT NOT NULL DEFAULT '[]',
    provenance_id TEXT NOT NULL REFERENCES provenance_records(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    UNIQUE (target_type, target_id, version)
);

CREATE TRIGGER trg_syntheses_no_overwrite
BEFORE UPDATE ON syntheses
BEGIN
    SELECT RAISE(ABORT, 'Sínteses são versionadas; gere uma nova versão em vez de sobrescrever.');
END;

-- Roteiros (entidade lógica) + Versões imutáveis de Roteiro (PROJECT.md §14, §17)
CREATE TABLE roteiros (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    use_case TEXT NOT NULL CHECK (use_case IN ('diagnostico', 'manutencao', 'implementacao')),
    privacy_class TEXT NOT NULL CHECK (
        privacy_class IN ('publico', 'autenticado', 'interno', 'pessoal')
    ),
    current_version INTEGER NOT NULL CHECK (current_version >= 1),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE roteiro_versions (
    id TEXT PRIMARY KEY,
    roteiro_id TEXT NOT NULL REFERENCES roteiros(id) ON DELETE CASCADE,
    version INTEGER NOT NULL CHECK (version >= 1),
    schema_version TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    trust_state TEXT NOT NULL CHECK (
        trust_state IN ('bruto', 'sintetizado', 'revisado', 'validado_em_execucao', 'obsoleto')
    ),
    spec_json TEXT NOT NULL,
    markdown_mirror TEXT NOT NULL,
    provenance_id TEXT REFERENCES provenance_records(id) ON DELETE RESTRICT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (roteiro_id, version)
);

CREATE INDEX idx_roteiro_versions_hash ON roteiro_versions(roteiro_id, version, content_hash);

-- Impede alterar o conteúdo substantivo de uma versão publicada de roteiro;
-- apenas trust_state, markdown_mirror e updated_at podem mudar após promoção/rebaixamento.
CREATE TRIGGER trg_roteiro_versions_immutable_content
BEFORE UPDATE ON roteiro_versions
WHEN
    NEW.roteiro_id != OLD.roteiro_id OR
    NEW.version != OLD.version OR
    NEW.schema_version != OLD.schema_version OR
    NEW.content_hash != OLD.content_hash OR
    NEW.spec_json != OLD.spec_json OR
    COALESCE(NEW.provenance_id, '') != COALESCE(OLD.provenance_id, '')
BEGIN
    SELECT RAISE(ABORT, 'Conteúdo de roteiro_versions é imutável; publique uma nova versão.');
END;

-- Relatórios de execução append-only vindos do harness externo (PROJECT.md §8, §14, §17)
CREATE TABLE execution_reports (
    id TEXT PRIMARY KEY,
    roteiro_id TEXT NOT NULL REFERENCES roteiros(id) ON DELETE RESTRICT,
    roteiro_version INTEGER NOT NULL CHECK (roteiro_version >= 1),
    roteiro_hash TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    harness_name TEXT NOT NULL,
    harness_version TEXT,
    environment TEXT NOT NULL,
    conclusao TEXT NOT NULL CHECK (
        conclusao IN ('sucesso', 'sucesso_com_desvios', 'falha', 'abortado')
    ),
    hash_matched INTEGER NOT NULL CHECK (hash_matched IN (0, 1)),
    promoted_trust INTEGER NOT NULL CHECK (promoted_trust IN (0, 1)),
    report_json TEXT NOT NULL,
    executed_at TEXT NOT NULL,
    ingested_at TEXT NOT NULL
);

CREATE INDEX idx_exec_reports_roteiro ON execution_reports(roteiro_id, roteiro_version);

CREATE TRIGGER trg_execution_reports_no_update
BEFORE UPDATE ON execution_reports
BEGIN
    SELECT RAISE(ABORT, 'Relatórios de execução são append-only e nunca podem ser editados.');
END;

CREATE TRIGGER trg_execution_reports_no_delete
BEFORE DELETE ON execution_reports
BEGIN
    SELECT RAISE(ABORT, 'Relatórios de execução são append-only e nunca podem ser removidos.');
END;

-- Fila de processamento com orçamento, pausa e retomada (PROJECT.md §9, §18)
CREATE TABLE processing_jobs (
    id TEXT PRIMARY KEY,
    stage TEXT NOT NULL,
    status TEXT NOT NULL CHECK (
        status IN ('pendente', 'em_execucao', 'pausado', 'concluido', 'falhou', 'cancelado')
    ),
    budget_limit_usd REAL CHECK (budget_limit_usd IS NULL OR budget_limit_usd >= 0.0),
    spent_usd REAL NOT NULL DEFAULT 0.0 CHECK (spent_usd >= 0.0),
    max_items INTEGER CHECK (max_items IS NULL OR max_items >= 1),
    processed_items INTEGER NOT NULL DEFAULT 0 CHECK (processed_items >= 0),
    cursor_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

MIGRATION_0002_SQL = """
-- Vetores de embedding para busca híbrida FTS5 + vetorial com RRF (PROJECT.md §22)
CREATE TABLE extraction_embeddings (
    extraction_id TEXT NOT NULL REFERENCES extractions(id) ON DELETE CASCADE,
    bookmark_id TEXT NOT NULL REFERENCES bookmarks(id) ON DELETE CASCADE,
    embedding_model TEXT NOT NULL,
    dimensions INTEGER NOT NULL CHECK (dimensions >= 1),
    vector_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (extraction_id, embedding_model)
);

CREATE INDEX idx_embeddings_model ON extraction_embeddings(embedding_model);
CREATE INDEX idx_embeddings_bookmark ON extraction_embeddings(bookmark_id);
"""

MIGRATIONS: tuple[Migration, ...] = (
    Migration(
        version=1,
        name="initial_foundation",
        sql=MIGRATION_0001_SQL,
    ),
    Migration(
        version=2,
        name="hybrid_search_embeddings",
        sql=MIGRATION_0002_SQL,
    ),
)
