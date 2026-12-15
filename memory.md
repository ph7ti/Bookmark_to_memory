# Bookmark_to_memory

## Fonte de verdade
`PROJECT.md` na raiz é a diretriz do projeto (v1.2, 2026-12-15). Toda decisão nova é comparada com ele; divergência exige atualizar o documento explicitamente.

## Decisões fixadas
- Aplicativo desktop (tray icon + janela de configuração) + extensão embutida. A extensão é cliente fino: não armazena a base e não guarda chaves de IA.
- Stack do serviço local: Python 3.12 (SQLite/FTS5, Pydantic, FastAPI, Uvicorn, Tkinter/pystray, Typer, HTTPX, Trafilatura).
- Comunicação extensão ↔ serviço local: HTTP em `127.0.0.1` (ou LAN privada RFC1918 opcional) autenticado por **chave HMAC-SHA256 compartilhada** (`X-B2M-Timestamp` + `X-B2M-Signature`, janela ±5 min, zero token manual) + validação estrita de `Host`/`Origin`. Bearer token mantido apenas para compatibilidade CLI/harness.
- Empacotamento desktop 100% offline via PyInstaller (`packaging/build_linux.sh` e `packaging/build_windows.ps1`), extraindo `extension/` com `src/signing_config.js` pré-pareado automaticamente.
- A extensão só orienta e produz roteiros. Execução fica em harness externo.
- Backup confiável = snapshot "as is" da página, imutável, endereçado por SHA-256 em CAS comprimido em disco e indexado no SQLite. Síntese é derivado versionado, nunca substituto da fonte.
- Separação entre `bookmark` (entidade canônica por URL normalizada) e `bookmark_source_ref` (referência por navegador/perfil/importação HTML).
- SQLite dono; Markdown é espelho de uma via; Obsidian é destino opcional.
- Privacidade é por classe (`publico`, `autenticado`, `interno`, `pessoal`), com classificação determinística pré-captura e hard gate no roteador de IA.
- Contratos versionados por JSON Schema (`roteiro.v1`, `relatorio.v1`) em JSON/YAML + espelho Markdown gerado.
- "Validado" só existe com relatório de execução externo cujo `(roteiro_id, roteiro_version, roteiro_hash)` case com a versão vigente.
- Busca híbrida em fases: FTS5 (Etapa 3) + vetorial/RRF (Etapa 4). Runtime local compatível com API OpenAI.
- Vocabulário: roteiro = especificação produzida aqui; skill = artefato do harness.

## Estado
Todas as 7 etapas do roteiro fundador (`PROJECT.md §24`) foram concluídas, verificadas com testes automatizados e publicadas no GitHub (`https://github.com/ph7ti/Bookmark_to_memory`, GPLv3):
1. Fundação (SQLite + CAS + máquina de confiança + contratos `roteiro.v1`/`relatorio.v1` + privacidade).
2. Captura (importação HTML, coletor HTTP sem cookies/robots.txt/rate-limit, extração via CAS, SimHash e deduplicação em 3 camadas).
3. Catálogo e busca (FTS5 BM25 + filtros estruturados, tópicos com soberania humana, espelho Markdown e importação explícita de notas Obsidian).
4. Síntese (provedores OpenAI-compatible, roteador com hard gate de privacidade e orçamento, síntese versionada com citação verificável, busca híbrida RRF e benchmark empírico registrado em `benchmarks/results_local_v1.md`).
5. Roteiros (geração ancorada em snapshots, revisão humana, versionamento e pacote de exportação para harness).
6. Retorno (ingestão append-only de relatórios externos, auditoria e feedback operacional).
7. Interface (serviço local FastAPI em `127.0.0.1` com Bearer + anti-DNS rebinding e extensão Chromium MV3 portável para Firefox como cliente fino).

Testes ponta a ponta em ambiente Proxmox (VM Browser + VM LLM `llama.cpp` com 12 modelos GGUF do HuggingFace e 18 favoritos reais) concluídos e registrados em `benchmarks/results_proxmox_e2e_v1.md`, com ajustes aplicados para detecção de login em 2 camadas, detecção de SPA (`apenas_js`), fallback `reasoning_content` e coerção tolerante de saída JSON.
