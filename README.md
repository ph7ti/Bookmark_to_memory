# Bookmark_to_memory

Transforma favoritos de navegador em uma **memória operacional pessoal**: pesquisável, rastreável e capaz de produzir procedimentos verificáveis (`roteiro.v1`) que um harness externo pode executar.

- **Diretriz e fonte de verdade:** [PROJECT.md](PROJECT.md)
- **Benchmark empírico de modelos locais:** [benchmarks/results_local_v1.md](benchmarks/results_local_v1.md)
- **Extensão de navegador (Chromium MV3 / Firefox):** [extension/README.md](extension/README.md)
- **Licença:** GNU General Public License v3.0 ([LICENSE](LICENSE))

## Arquitetura e princípios

- **Snapshot imutável vs. síntese derivada:** o conteúdo original é preservado *as is* em Content-Addressed Store (CAS) por SHA-256; sínteses são versionadas com `Provenance` obrigatória e nunca substituem a fonte.
- **SQLite dono da verdade:** Markdown e Obsidian são espelhos de uma via; edições humanas voltam apenas por importação explícita (`b2m import-note`).
- **Privacidade por classe:** `publico`, `autenticado`, `interno` e `pessoal`, com classificação determinística pré-captura e *hard gate* no roteador de IA.
- **Validação real:** `validado_em_execucao` só existe mediante relatório externo (`relatorio.v1`) com casamento exato de `(roteiro_id, roteiro_version, roteiro_hash)`.
- **Fronteira de segurança:** chaves de provedores de IA vivem apenas no serviço local (nunca na extensão); o serviço HTTP escuta estritamente em `127.0.0.1` com token Bearer local + proteção contra DNS rebinding.

## Instalação e uso rápido

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[api,capture,dev]"

# 1. Inicializar base SQLite + CAS
.venv/bin/b2m init

# 2. Importar favoritos HTML (ou sincronizar via extensão)
.venv/bin/b2m import-html bookmarks.html

# 3. Capturar snapshots, extrair texto/SimHash e deduplicar
.venv/bin/b2m capture --max-items 50
.venv/bin/b2m extract
.venv/bin/b2m deduplicate

# 4. Consultar memória (FTS5 ou híbrida RRF)
.venv/bin/b2m search "pg_repack"
.venv/bin/b2m index-embeddings
.venv/bin/b2m hybrid-search "compactar tabela postgres sem lock"

# 5. Subir serviço local para a extensão Chromium/Firefox e harness
.venv/bin/b2m serve --print-token
```

## Testes e qualidade

```bash
.venv/bin/pytest -v
.venv/bin/ruff check src tests
```
