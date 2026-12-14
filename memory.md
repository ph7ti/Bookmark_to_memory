# Bookmark_to_memory

## Fonte de verdade
`PROJECT.md` na raiz é a diretriz do projeto (v1.1, 2026-12-14). Toda decisão nova é comparada com ele; divergência exige atualizar o documento explicitamente.

## Decisões fixadas
- Extensão + serviço local. A extensão é cliente: não armazena a base, não guarda chaves de API.
- Stack do serviço local: Python 3.12 (SQLite/FTS5, Pydantic, FastAPI, Typer, HTTPX, Trafilatura).
- Comunicação extensão ↔ serviço local: HTTP em `127.0.0.1` com token secreto local + validação estrita de `Host`/`Origin`. Alvo v1: Chromium MV3 (WebExtension portável para Firefox).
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
Etapas 1 (Fundação), 2 (Captura), 3 (Catálogo e busca), 4 (Síntese + benchmark empírico de modelos locais), 5 (Roteiros) e 6 (Retorno: ingestão de relatórios externos, auditoria append-only e feedback operacional) concluídas e verificadas.
Resultados empíricos registrados em `benchmarks/results_local_v1.md`: `LFM2 1.2B Extract (Q8_0)` (100% JSON, 90% fidelidade, 6% invenção, 17,9s), `LFM3 1.7B (Q8_0)` (100% JSON, 97% fidelidade, 15% invenção, 35,9s) e `Qwen3 4B Instruct 2507 (Q4_K_M)` (100% JSON, 92% fidelidade, 0% invenção, 54,1s).
Próxima e última etapa: Etapa 7 (Interface: API local FastAPI em 127.0.0.1 com token Bearer + validação de Host/Origin e extensão de navegador Chromium MV3 portável para Firefox como cliente fino).
