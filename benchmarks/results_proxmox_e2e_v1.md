# Relatório de Testes Ponta a Ponta no Ambiente Proxmox (`v1`)

Executado em 2026-12-15 com duas VMs KVM dedicadas em Proxmox (Ubuntu 26.04 Cloud-Init):
- **VM Browser (`b2m-browser`)**: 2 vCPU, 3 GB RAM, 20 GB — `Bookmark_to_memory`, `b2m serve` em `127.0.0.1:8765`, Chromium 160 + extensão MV3 carregada via Playwright/Xvfb.
- **VM LLM (`b2m-llm`)**: 6 vCPU (`host` AVX2, sem GPU dedicada), 12 GB RAM, 80 GB — `llama.cpp` (`b13331`) servindo 12 modelos GGUF baixados do HuggingFace.

## 1. Validação da extensão Chromium MV3 e captura real (18 favoritos seletivos)

- **Extensão Chromium MV3:** carregada no Chromium 160 real (`--load-extension`), autenticada via token Bearer local em `127.0.0.1:8765`, exibindo `online (18 favs)` e retornando resultados reais na busca FTS5.
- **Captura real de 18 favoritos (após correções aplicadas):**
  - **10 `capturado`** (documentação técnica Proxmox, Ansible, Microsoft Learn PT-BR, GitHub Issue/Gist, 4Linux PT-BR, Veeam — 129 a 9.050 palavras extraídas).
  - **4 `autenticado / login`** descartados antes da captura HTTP (sites SharePoint corporativos e URLs `/login` / `/user/login`).
  - **1 `apenas_js`** detectado corretamente (portal SPA que retornava apenas `<title>` + `<script>`).
  - **3 `bloqueio`** detectados corretamente (sites com Cloudflare/`robots.txt` restritivo).

## 2. Avaliação dos 13 modelos solicitados (`llama.cpp` CPU-only, 6 vCPU, timeout 120 s)

Cada modelo foi avaliado em **2 favoritos reais capturados** (Proxmox Storage EN + 4Linux Kubernetes PT-BR, `max_chars=2500`) + **1 página de login disfarçada** (URL neutra com corpo de tela SSO para validar a detecção pelo próprio modelo via `is_login_page: true`).

| Modelo (GGUF) | Quant. | Tamanho | Reais OK | Citações verif. | Login detectado | Latência média | Observação (CPU-only 6 vCPU) |
|---|---|---:|---:|---:|:---:|---:|---|
| **LFM3-Omni-2B** | `Q4_K_M` | 1,02 GB | **2/2** | **50%** | **SIM** | **38,5 s** | Melhor equilíbrio geral em CPU |
| **LFM2.5-VL-1.6B-Extract** | `Q4_K_M` | 0,68 GB | **2/2** | 0% | **SIM** | **24,7 s** | Mais rápido e estável em JSON + login |
| **LFM2.5-1.2B** | `Q4_K_M` | 0,68 GB | 2/3* | 50%* | NÃO* | 59,3 s* | Medido na rodada anterior (antes da coerção de `citations`) |
| **RTILA-Assistant-Mini** | `Q4_K_M` | 2,33 GB | 1/2 | 0% | NÃO | 60,9 s | Emitiu `key_points` como dicts (corrigido em `SynthesisOutput`) |
| **Schematron-3B** | `Q4_K_M` | 1,90 GB | 0/2 | — | **SIM** | 91,0 s | Detectou login; timeout (>120 s) nos textos longos em CPU |
| **Phi-3-Mini-3.8B** | `Q4_K_M` | 2,23 GB | 0/2 | — | **SIM** | 100,0 s | Detectou login; timeout (>120 s) nos textos longos em CPU |
| **Qwen2.5-7B** | `Q4_K_M` | 4,36 GB | 0/2 | — | **SIM** | 107,1 s | Detectou login; 7B denso exige GPU ou timeout >180 s em CPU |
| **Llama-3.1-8B** | `Q4_K_M` | 4,58 GB | 0/2 | — | **SIM** | 114,2 s | Detectou login; 8B denso exige GPU ou timeout >180 s em CPU |
| **LFM3-1.7B** | `Q4_K_M` | 1,02 GB | 0/2 | — | NÃO | 75,3 s | Em `--jinja`, retornou saída em `reasoning_content` (corrigido em `providers.py`) |
| **LFM2.5-8B-A1B** | `Q4_0` | 4,51 GB | 0/2 | — | NÃO | 93,6 s | Saída não-JSON sob `--jinja` em `max_tokens=1024` |
| **Mistral-7B-v0.3** | `Q4_K_M` | 4,07 GB | 0/2 | — | NÃO | >120 s | Timeout em CPU-only 6 vCPU |
| **Schematron-8B** | `Q4_K_M` | 4,58 GB | 0/2 | — | NÃO | >120 s | Timeout em CPU-only 6 vCPU |
| **WebScrapeAgent-7B** | — | — | — | — | — | — | Sem arquivo GGUF no HuggingFace (apenas safetensors) |

## 3. Ajustes aplicados no código a partir dos testes reais

1. **Descarte de páginas de login em duas camadas:**
   - Pré-captura em `domain/privacy.py` (`is_login_url`: `/login`, `/user/login`, `/signin`, hosts SSO e `*.sharepoint.com`, além de subdomínios `.interno.`).
   - Pós-captura / modelo em `capture/fetcher.py` (títulos/formulários de login) e `ai/synthesis.py` (`is_login_page: true` → reclassifica favorito como `autenticado / login` e descarta via `LoginPageDiscardedError`).
2. **Detecção de SPA JS-only (`apenas_js`):** `capture/fetcher.py` agora detecta shells mínimos só com `<title>` + `<script>` (< 80 chars visíveis), evitando salvar páginas vazias como `capturado`.
3. **Resiliência para modelos locais compactos e *thinking*:**
   - `ai/providers.py`: fallback automático para `message.reasoning_content` quando `message.content` vier vazio em `llama.cpp --jinja`.
   - `ai/synthesis.py`: coerção tolerante em `SynthesisOutput` para `citations`, `relations` e `key_points`, além de `max_chars` configurável para cenários CPU-only.
4. **Higiene de repositório:** `.gitignore` atualizado com `favoritos_*.html` para impedir commit acidental de favoritos pessoais.
