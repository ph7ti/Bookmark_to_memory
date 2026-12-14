"""Testes da Etapa 2 — Captura, extração via CAS, estados de falha e deduplicação."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from bookmark_memory.capture.dedup import run_deduplication
from bookmark_memory.capture.extractor import compute_simhash, extract_from_html, hamming_distance
from bookmark_memory.capture.fetcher import SnapshotFetcher
from bookmark_memory.capture.html_import import import_bookmarks_html_file, parse_bookmarks_html
from bookmark_memory.capture.pipeline import CapturePipeline
from bookmark_memory.capture.robots import DomainRateLimiter, RobotsPolicy
from bookmark_memory.cli import app
from bookmark_memory.domain.enums import CaptureStatus, PrivacyClass
from bookmark_memory.storage.cas import ContentAddressedStore
from bookmark_memory.storage.database import Database
from bookmark_memory.storage.repository import FoundationRepository

runner = CliRunner()

SAMPLE_NETSCAPE_HTML = """<!DOCTYPE NETSCAPE-Bookmark-file-1>
<META HTTP-EQUIV="Content-Type" CONTENT="text/html; charset=UTF-8">
<TITLE>Bookmarks</TITLE>
<H1>Bookmarks</H1>
<DL><p>
    <DT><H3>Infra</H3>
    <DL><p>
        <DT><H3>PostgreSQL</H3>
        <DL><p>
            <DT><A HREF="https://docs.example.org/pg-wal?utm_source=x" ADD_DATE="1700000000">PG</A>
            <DT><A HREF="http://192.168.1.50:8006/" ADD_DATE="1700000100">Proxmox Local</A>
        </DL><p>
    </DL><p>
    <DT><A HREF="chrome://settings/sync" ADD_DATE="1700000200">Chrome Sync</A>
    <DT><A HREF="file:///home/user/runbook.md" ADD_DATE="1700000300">Local Notes</A>
</DL><p>
"""

ARTICLE_BODY = (
    "PostgreSQL write-ahead logging ensures durability and crash recovery across restarts. "
    "When tuning checkpoint_timeout and max_wal_size on Linux servers running systemd, "
    "always monitor disk I/O throughput and verify archive_command exit codes carefully. "
    "Using pg_repack avoids exclusive locks during table bloat maintenance while keeping "
    "active queries responsive under production workloads. Always verify free disk space "
    "and maintain a tested rollback procedure before starting storage operations."
)


@pytest.fixture
def repo(tmp_path: Path) -> FoundationRepository:
    db = Database(tmp_path / "memory.db")
    db.migrate()
    cas = ContentAddressedStore(tmp_path / "cas")
    return FoundationRepository(db, cas)


def test_netscape_html_import_preserves_folders_and_is_idempotent(
    repo: FoundationRepository, tmp_path: Path
) -> None:
    parsed = parse_bookmarks_html(SAMPLE_NETSCAPE_HTML)
    assert len(parsed) == 4
    assert parsed[0].folder_path == "Infra/PostgreSQL"
    assert parsed[0].title == "PG"
    assert parsed[0].browser_created_at is not None

    html_file = tmp_path / "bookmarks.html"
    html_file.write_text(SAMPLE_NETSCAPE_HTML, encoding="utf-8")

    s1 = import_bookmarks_html_file(repo, html_file, profile_id="mobile-html")
    s2 = import_bookmarks_html_file(repo, html_file, profile_id="mobile-html")

    assert s1.created_bookmarks == 4
    assert s2.created_bookmarks == 0
    assert s2.existing_bookmarks == 4
    assert repo.get_stats()["bookmarks"] == 4
    assert repo.get_stats()["bookmark_source_refs"] == 4


def test_rate_limiter_enforces_per_domain_interval() -> None:
    current = [100.0]
    sleeps: list[float] = []

    def fake_clock() -> float:
        return current[0]

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        current[0] += seconds

    limiter = DomainRateLimiter(min_interval_seconds=2.0, clock=fake_clock, sleeper=fake_sleep)
    assert limiter.wait_for_host("example.org") == 0.0
    current[0] += 0.5
    assert limiter.wait_for_host("example.org") == pytest.approx(1.5)
    # Outro domínio não precisa esperar pelo domínio anterior
    assert limiter.wait_for_host("other.org") == 0.0
    assert sleeps == [pytest.approx(1.5)]


def test_fetcher_detects_all_explicit_inaccessibility_states_and_respects_robots() -> None:
    seen_cookies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_cookies.append(request.headers.get("cookie"))
        url = str(request.url)

        if url.endswith("/robots.txt"):
            if "blocked-robots.example" in url:
                return httpx.Response(200, text="User-agent: *\nDisallow: /secret\n")
            return httpx.Response(404)

        if "blocked-robots.example/secret" in url:
            return httpx.Response(200, text="<html><body>Should not fetch</body></html>")
        if "ok.example/article" in url:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html; charset=utf-8", "Set-Cookie": "sid=secret123"},
                text=(
                    f"<html><head><title>PG Guide</title></head>"
                    f"<body><article>{ARTICLE_BODY}</article></body></html>"
                ),
            )
        if "status.example/401" in url:
            return httpx.Response(401, text="Unauthorized")
        if "status.example/402" in url:
            return httpx.Response(402, text="Payment Required")
        if "status.example/403" in url:
            return httpx.Response(403, text="Forbidden")
        if "status.example/404" in url:
            return httpx.Response(404, text="Not Found")
        if "status.example/503" in url:
            return httpx.Response(503, text="Service Unavailable")
        if "paywall.example/news" in url:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text=(
                    '<html><script type="application/ld+json">'
                    '{"isAccessibleForFree": false}</script>'
                    "<body><div class='paywall-overlay'>"
                    "Subscribe to continue reading</div></body></html>"
                ),
            )
        if "login.example/private" in url:
            return httpx.Response(
                302,
                headers={"Location": "https://login.example/accounts/login"},
            )
        if "login.example/accounts/login" in url:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text='<html><body><form><input type="password" name="p"></form></body></html>',
            )
        if "spa.example/app" in url:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text=(
                    '<html><body><div id="root"></div>'
                    "<noscript>You need to enable JavaScript to run this app.</noscript>"
                    "<script src='/bundle.js'></script></body></html>"
                ),
            )
        if "huge.example/dump" in url:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                content=b"A" * 5000,
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    client = httpx.Client(transport=transport, follow_redirects=True)
    limiter = DomainRateLimiter(min_interval_seconds=0.0)

    fetcher = SnapshotFetcher(
        client=client,
        robots_policy=RobotsPolicy(respect_robots=True),
        rate_limiter=limiter,
        max_bytes=2048,
    )

    assert (
        fetcher.fetch(
            "https://blocked-robots.example/secret", privacy_class=PrivacyClass.PUBLICO
        ).status
        == CaptureStatus.BLOQUEIO
    )
    assert (
        fetcher.fetch("https://status.example/401", privacy_class=PrivacyClass.PUBLICO).status
        == CaptureStatus.LOGIN
    )
    assert (
        fetcher.fetch("https://status.example/402", privacy_class=PrivacyClass.PUBLICO).status
        == CaptureStatus.PAYWALL
    )
    assert (
        fetcher.fetch("https://status.example/403", privacy_class=PrivacyClass.PUBLICO).status
        == CaptureStatus.BLOQUEIO
    )
    assert (
        fetcher.fetch("https://status.example/404", privacy_class=PrivacyClass.PUBLICO).status
        == CaptureStatus.MORTA
    )
    assert (
        fetcher.fetch("https://status.example/503", privacy_class=PrivacyClass.PUBLICO).status
        == CaptureStatus.ERRO_TEMPORARIO
    )
    assert (
        fetcher.fetch("https://paywall.example/news", privacy_class=PrivacyClass.PUBLICO).status
        == CaptureStatus.PAYWALL
    )
    assert (
        fetcher.fetch("https://login.example/private", privacy_class=PrivacyClass.PUBLICO).status
        == CaptureStatus.LOGIN
    )
    assert (
        fetcher.fetch("https://spa.example/app", privacy_class=PrivacyClass.PUBLICO).status
        == CaptureStatus.APENAS_JS
    )
    assert (
        fetcher.fetch("https://huge.example/dump", privacy_class=PrivacyClass.PUBLICO).status
        == CaptureStatus.GRANDE_DEMAIS
    )
    assert (
        fetcher.fetch("https://ok.example/article", privacy_class=PrivacyClass.AUTENTICADO).status
        == CaptureStatus.LOGIN
    )

    # Captura válida + segunda requisição confirma que Set-Cookie nunca é reenviado
    ok1 = fetcher.fetch("https://ok.example/article", privacy_class=PrivacyClass.PUBLICO)
    ok2 = fetcher.fetch("https://ok.example/article", privacy_class=PrivacyClass.PUBLICO)
    assert ok1.status == CaptureStatus.CAPTURADO
    assert ok1.raw_content is not None
    assert ok2.status == CaptureStatus.CAPTURADO
    assert all(c is None for c in seen_cookies)

    # Exceção explícita de domínio em robots.txt permite captura
    fetcher_exc = SnapshotFetcher(
        client=client,
        robots_policy=RobotsPolicy(
            respect_robots=True, allowed_exception_domains={"blocked-robots.example"}
        ),
        rate_limiter=limiter,
    )
    assert (
        fetcher_exc.fetch(
            "https://blocked-robots.example/secret", privacy_class=PrivacyClass.PUBLICO
        ).status
        == CaptureStatus.CAPTURADO
    )
    client.close()


def test_extraction_from_cas_and_three_layer_deduplication(repo: FoundationRepository) -> None:
    """Critério de aceite (§18): mesmo texto em domínios distintos + canônico + SimHash."""
    repo.register_source_profile(profile_id="p1", kind="chromium", label="Chrome")

    # 1 e 2: Mesmo texto exato em dois domínios distintos
    bm_origin = repo.upsert_bookmark_delta(
        source_profile_id="p1",
        browser_guid="g-origin",
        url="https://blog.alice.dev/postgres-wal-tuning",
        title="Postgres WAL Tuning",
    )
    bm_mirror = repo.upsert_bookmark_delta(
        source_profile_id="p1",
        browser_guid="g-mirror",
        url="https://mirror.repost-hub.org/alice/postgres-wal-tuning",
        title="Postgres WAL Tuning (Repost)",
    )
    # 3: Link canônico apontando para bm_origin com texto ligeiramente diferente
    bm_canonical = repo.upsert_bookmark_delta(
        source_profile_id="p1",
        browser_guid="g-canon",
        url="https://syndicated.news/p/12345",
        title="Syndicated PG Post",
    )
    # 4: Quase-duplicata via SimHash (mesmo texto longo com frase extra no final)
    bm_near = repo.upsert_bookmark_delta(
        source_profile_id="p1",
        browser_guid="g-near",
        url="https://devnotes.example.net/pg-wal-copy",
        title="PG WAL Copy",
    )
    # 5: Artigo totalmente distinto (não deve entrar no grupo)
    bm_other = repo.upsert_bookmark_delta(
        source_profile_id="p1",
        browser_guid="g-other",
        url="https://wireguard.example.org/mesh-routing",
        title="WireGuard Mesh",
    )

    html_origin = (
        f"<html><head><title>Postgres WAL Tuning</title>"
        f'<link rel="canonical" href="https://blog.alice.dev/postgres-wal-tuning">'
        f"</head><body><article><h1>Postgres WAL Tuning</h1>"
        f"<p>{ARTICLE_BODY}</p></article></body></html>"
    ).encode()
    html_mirror = (
        f"<html><head><title>Repost: Postgres WAL</title></head>"
        f"<body><main><p>{ARTICLE_BODY}</p></main></body></html>"
    ).encode()
    html_canonical = (
        b"<html><head><title>Syndicated</title>"
        b'<link rel="canonical" href="https://blog.alice.dev/postgres-wal-tuning">'
        b"</head><body><article><p>Resumo sindicado do guia de WAL.</p></article></body></html>"
    )
    html_near = (
        f"<html><head><title>Near copy</title></head>"
        f"<body><article><p>{ARTICLE_BODY} Updated notes for Debian 12.</p></article></body></html>"
    ).encode()
    html_other = (
        b"<html><head><title>WireGuard Mesh Routing</title></head>"
        b"<body><article><p>WireGuard creates encrypted point to point VPN tunnels using modern "
        b"cryptography primitives such as Noise protocol, Curve25519, and ChaCha20Poly1305. "
        b"Configure AllowedIPs and PersistentKeepalive for NAT traversal across private subnets "
        b"and verify handshake timestamps using wg show on every peer node.</p>"
        b"</article></body></html>"
    )

    pages = {
        "https://blog.alice.dev/postgres-wal-tuning": html_origin,
        "https://mirror.repost-hub.org/alice/postgres-wal-tuning": html_mirror,
        "https://syndicated.news/p/12345": html_canonical,
        "https://devnotes.example.net/pg-wal-copy": html_near,
        "https://wireguard.example.org/mesh-routing": html_other,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(404)
        if url in pages:
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=pages[url])
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
    fetcher = SnapshotFetcher(client=client, rate_limiter=DomainRateLimiter(0.0))
    pipeline = CapturePipeline(repo, fetcher=fetcher)

    cap_summary = pipeline.capture_pending()
    assert cap_summary.processed == 5
    assert cap_summary.captured == 5

    ext_summary = pipeline.extract_pending()
    assert ext_summary.extracted == 5
    # Re-execução de extração é idempotente
    assert pipeline.extract_pending().extracted == 0

    # Verifica que FTS5 foi populado na extração
    with repo.db.transaction() as conn:
        fts_hits = conn.execute(
            "SELECT bookmark_id FROM extractions_fts WHERE extractions_fts MATCH 'pg_repack'"
        ).fetchall()
        assert len(fts_hits) >= 2

    # Deduplicação em 3 camadas
    dedup = run_deduplication(repo, simhash_max_distance=10)
    assert dedup.groups_created == 1
    assert dedup.bookmarks_grouped == 4

    with repo.db.transaction() as conn:
        rows = {
            r["id"]: r["duplicate_group_id"]
            for r in conn.execute("SELECT id, duplicate_group_id FROM bookmarks").fetchall()
        }
        group = conn.execute("SELECT primary_bookmark_id, reason FROM duplicate_groups").fetchone()

    assert rows[bm_origin.bookmark_id] is not None
    assert (
        rows[bm_origin.bookmark_id]
        == rows[bm_mirror.bookmark_id]
        == rows[bm_canonical.bookmark_id]
        == rows[bm_near.bookmark_id]
    )
    assert rows[bm_other.bookmark_id] is None
    # A URL canônica original vence como primary_bookmark_id
    assert group["primary_bookmark_id"] == bm_origin.bookmark_id
    client.close()


def test_simhash_similarity_and_tech_detection() -> None:
    s1 = compute_simhash(ARTICLE_BODY)
    s2 = compute_simhash(ARTICLE_BODY + " Extra verification step.")
    s3 = compute_simhash("Completely unrelated recipe about baking sourdough bread with rye flour.")

    assert hamming_distance(s1, s2) <= 10
    assert hamming_distance(s1, s3) > hamming_distance(s1, s2)

    html_sample = (
        f"<html><head><title>PG + Systemd</title></head>"
        f"<body><article>{ARTICLE_BODY}</article></body></html>"
    ).encode()
    extracted = extract_from_html(
        html_sample,
        source_url="https://example.org/pg",
    )
    assert "postgresql" in extracted.detected_tech
    assert "systemd" in extracted.detected_tech
    assert "linux" in extracted.detected_tech


def test_cli_import_html_and_deduplicate(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    html_file = tmp_path / "bookmarks.html"
    html_file.write_text(SAMPLE_NETSCAPE_HTML, encoding="utf-8")

    res_imp = runner.invoke(app, ["import-html", str(html_file), "--data-dir", str(data_dir)])
    assert res_imp.exit_code == 0
    assert "Novos:       4" in res_imp.stdout

    res_dedup = runner.invoke(app, ["deduplicate", "--data-dir", str(data_dir)])
    assert res_dedup.exit_code == 0
    assert "Deduplicação concluída" in res_dedup.stdout
