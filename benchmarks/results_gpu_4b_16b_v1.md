# Avaliação Empírica de Modelos 4B–16B em Servidor GPU (`synthesis-v1.2`)

Executado em 2026-12-15 via servidor local `llama.cpp` com GPU, avaliando **7 modelos de 4B a 16B** sobre **3 favoritos reais capturados** (`max_chars=6000`: Proxmox Storage Wiki EN, 4Linux Kubernetes Finalizers PT-BR e Veeam PowerShell Getting Started EN) + **1 página de login SSO disfarçada**.

## Resultados

| Modelo | Quant. | Reais OK | Citações verificadas | Login detectado | Latência média | Diagnóstico |
|---|---|---:|---:|:---:|---:|---|
| **Qwen3 4B Instruct 2507** | `Q4_K_M` | **2/3** | **100% (8/8)** | **SIM** | 101,6 s | **Melhor qualidade operacional:** extraiu comandos exatos (`kubectl get/delete`), pré-requisitos (`PowerShell 5.1`, papel `Veeam Backup Administrator`) e citações 100% literais |
| **DeepSeek Coder V2 Lite 16B** | `Q4_K_M` | 1/3 | 50% (1/2) | **SIM** | 74,4 s | Extraiu pré-requisitos corretos no Veeam; falhou em fechar JSON nos outros 2 casos |
| LFM2.5 8B A1B | `Q4_0` | 0/3 | — | *parcial* | 54,5 s | Detectou `is_login_page: true` omitindo `summary` (agora tratado por descarte antecipado); JSON truncado nos textos longos |
| Qwen3.5 4B | `Q4_K_S` | 0/3 | — | NÃO | 114,1 s | Modelo *thinking* por padrão; consumiu `max_tokens=1024` antes de fechar JSON |
| Gemma 4 E4B It | `Q4_K_M` | 0/3 | — | NÃO | 130,7 s | Modelo *thinking* por padrão; truncou JSON / timeout |
| Qwopus3.5 9B Coder | `Q4_K_M` | 0/3 | — | NÃO | >150 s | Timeout (150 s) em modo *thinking* |
| Gemma4 V2 12B | `Q4_K_M` | 0/3 | — | NÃO | >150 s | Timeout (150 s) em modo *thinking* |

## Conclusão e recomendação de roteamento (`PROJECT.md §12`)

1. **Vencedor disparado para síntese operacional local:** **`Qwen3 4B Instruct 2507 (Q4_K_M)`** (modelo *non-thinking / Instruct*). Foi o único a extrair **conhecimento operacional acionável** (comandos `kubectl` completos, versões e permissões exatas, 4 tópicos coerentes, **8/8 citações literais verificadas** e detecção de login `SIM`).
2. **Lição arquitetural sobre modelos *thinking* (`Qwen3.5`, `Gemma 4`, `Qwopus`):** em modo de raciocínio ativo com `max_tokens=1024`, eles consomem todo o orçamento de tokens pensando e truncam o JSON. Para catalogação e síntese estruturada local, **modelos Instruct diretos** (`Qwen3 4B Instruct 2507`, `LFM2 1.2B Extract`, `LFM3-Omni-2B`) são muito mais previsíveis e confiáveis.
3. **Ajuste aplicado a partir deste teste:** descarte antecipado de `is_login_page: true` em `ai/synthesis.py` antes da validação de `summary` (beneficiando modelos que devolvem apenas `{"is_login_page": true}` ao descartar páginas de login) + validador anti-placeholder em `SynthesisOutput`.
