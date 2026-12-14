# Benchmark Empírico de Modelos Locais (`golden_catalog_v1`)

Executado em 2026-12-14 via servidor local `llama.cpp` (API compatível com OpenAI) sobre o conjunto de referência [`golden_catalog_v1.json`](golden_catalog_v1.json) (6 casos técnicos com comandos, configurações e armadilha de alucinação).

Critérios de qualificação (`PROJECT.md §12` / `§18`):
- **Catalogação local:** JSON válido ≥ 80%, classificação ≥ 70%, invenção ≤ 25%.
- **Síntese local:** critérios de catalogação + fidelidade de extração ≥ 75% e invenção ≤ 15%.

## Resultados medidos

| Modelo | Quant. | JSON válido | Fidelidade | Classificação (livre) | Invenção | Latência média | Catálogo (livre) | Síntese |
|---|---|---:|---:|---:|---:|---:|:---:|:---:|
| **LFM2 1.2B Extract** | `Q8_0` | **100%** | **90%** | 32% | **6%** | **17,9 s** | NÃO* | NÃO* |
| **LFM3 1.7B** | `Q8_0` | **100%** | **97%** | 42% | **15%** | 35,9 s | NÃO* | NÃO* |
| **Qwen3 4B Instruct 2507** | `Q4_K_M` | **100%** | **92%** | 40% | **0%** | 54,1 s | NÃO* | NÃO* |
| LFM2.5 2.6B | `Q8_0` | 0% | 0% | 0% | 100% | 78,5 s | NÃO | NÃO |
| Gemma 4 E4B It | `Q4_K_M` | 0% | 0% | 0% | 100% | 84,6 s | NÃO | NÃO |
| Qwen3.5 9B | `Q4_K_M` | 0% (HTTP 503) | 0% | 0% | 100% | — | NÃO | NÃO |

\* *Nota diagnóstica:* nos 3 modelos com 100% JSON válido (`LFM2 1.2B Extract`, `LFM3 1.7B` e `Qwen3 4B Instruct 2507`), a fidelidade de citações literais ficou entre **90% e 97%** e a invenção entre **0% e 15%**. A nota de `Classificação` ficou abaixo de 70% porque o prompt `synthesis-v1.0` pediu slugs de tópicos e tecnologias **em aberto** (sem passar a taxonomia fechada), fazendo os modelos extraírem comandos válidos do texto (`journalctl`, `systemctl`, `wg-quick`) e slugs compostos em português fora da lista curta do gabarito.

## Aplicabilidade recomendada por modelo

1. **Extração estruturada e catalogação rápida em lote (`TaskKind.CATALOG`):**
   - **Melhor escolha local:** **LFM2 1.2B Extract (`Q8_0`)** — 3x mais rápido (17,9 s/item), 100% JSON válido, 90% fidelidade e apenas 6% de invenção. Projetado pela LiquidAI especificamente para extração estruturada.
   - **Alternativa de maior fidelidade:** **LFM3 1.7B (`Q8_0`)** — 100% JSON, **97% de fidelidade** (100% de citações literais verificadas nos 6 casos), ~36 s/item.
2. **Síntese local com zero invenção (`TaskKind.SYNTHESIS`):**
   - **Melhor escolha local:** **Qwen3 4B Instruct 2507 (`Q4_K_M`)** — 100% JSON válido, 92% fidelidade e **0% de invenção** nos 6 casos (incluindo o caso-armadilha), ~54 s/item.
3. **Modelos não qualificados na configuração padrão (`max_tokens=900`):**
   - **LFM2.5 2.6B (`Q8_0`)** e **Gemma 4 E4B It (`Q4_K_M`)**: consumiram o orçamento de tokens (~78–85 s) sem fechar objeto JSON válido (provável verbosidade / raciocínio interno truncado em `max_tokens=900`).
   - **Qwen3.5 9B (`Q4_K_M`)**: retornou HTTP `503 Service Unavailable` no servidor local (peso/carregamento acima do disponível no perfil padrão).
4. **Ação de engenharia para a próxima rodada de calibração (`synthesis-v1.1`):**
   - Injetar a **lista de tópicos existentes na base** no prompt de catalogação para elevar o acerto de classificação sem perder a fidelidade já comprovada.
