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
- **Fronteira de segurança:** chaves de provedores de IA vivem apenas no serviço local (`<data_dir>/.env`, `chmod 0600` — nunca na extensão); a comunicação extensão ↔ aplicativo usa assinatura compartilhada **HMAC-SHA256** (`X-B2M-Timestamp` + `X-B2M-Signature`, sem token manual) + proteção anti-DNS rebinding (localhost ou LAN privada RFC1918 opcional).

## Aplicativo Desktop (Tray Icon + GUI + Extensão Embutida)

A experiência principal é um executável desktop multiplataforma (**Linux** e **Windows**) que inicia minimizado na bandeja do sistema (*system tray*), abre a janela apenas para configuração e já traz a extensão embutida e pré-pareada via HMAC-SHA256 (100% offline):

```bash
# Instalar dependências desktop (inclui pystray e Pillow; no Linux instale também python3-tk)
python3 -m venv .venv
.venv/bin/pip install -e ".[api,capture,desktop,dev]"

# Executar em modo desktop (use --show na primeira vez para abrir a janela de configuração)
.venv/bin/b2m-desktop --show
```

### Gerar executável único (PyInstaller)

- **Linux:** `./packaging/build_linux.sh` → gera `dist/Bookmark_to_memory`
- **Windows (PowerShell):** `.\packaging\build_windows.ps1` → gera `dist\Bookmark_to_memory.exe`

Ao iniciar, o executável extrai automaticamente a extensão já pareada em `<data_dir>/installed_extension` (sem precisar baixar separadamente nem colar token). Na aba **Serviço & Extensão**, clique em **Abrir pasta da Extensão** e carregue-a em `chrome://extensions` (ou `edge://extensions` / `about:debugging` no Firefox).

## Uso via CLI (opcional / automação)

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
