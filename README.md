# Bookmark_to_memory

Transforma favoritos de navegador em uma **memória operacional pessoal**: pesquisável, rastreável e capaz de produzir procedimentos verificáveis (`roteiro.v1`) que um harness externo pode executar.

- **Diretriz e fonte de verdade:** [PROJECT.md](PROJECT.md)
- **Licença:** GNU General Public License v3.0 ([LICENSE](LICENSE))

## Princípios centrais

- **Snapshot imutável vs. síntese derivada:** o conteúdo original é preservado *as is* em armazenamento endereçado por SHA-256 (CAS); sínteses são versionadas com proveniência obrigatória e nunca substituem a fonte.
- **SQLite dono da verdade:** Markdown é espelho gerado de uma via; Obsidian é destino opcional.
- **Privacidade por classe:** `publico`, `autenticado`, `interno` e `pessoal`, com classificação determinística pré-captura e bloqueio rígido no roteador de IA.
- **Validação real:** `validado_em_execucao` só existe mediante relatório externo (`relatorio.v1`) com casamento exato de `(roteiro_id, roteiro_version, roteiro_hash)`.

## Início rápido

```bash
python3 -m venv .venv
.venv/bin/pip install -e ".[capture,dev]"
.venv/bin/b2m init
.venv/bin/b2m status
```

## Testes

```bash
.venv/bin/pytest -v
.venv/bin/ruff check src tests
```
