# Extensão de Navegador — Bookmark_to_memory

Cliente fino WebExtension (Manifest V3) para **Chromium** (Chrome, Brave, Edge, Vivaldi) e portável para **Firefox** (≥ 121).

## Princípios de segurança (`PROJECT.md §5, §18, §22`)
- **Não armazena a base** — apenas envia deltas idempotentes e consulta o serviço local em `127.0.0.1`.
- **Não guarda chaves de provedores de IA** — apenas o token Bearer local (`.local_api_token`) do serviço na sua máquina.
- **Captura manual explícita (`browser_tab_manual`)** — para páginas marcadas como `apenas_js`, o envio do HTML da aba só ocorre quando você clica explicitamente em *"Enviar snapshot desta aba"*.

## Como carregar

1. Inicie o serviço local na sua máquina e copie o token Bearer:
   ```bash
   .venv/bin/b2m serve --print-token
   ```
2. **Chromium / Chrome / Brave / Edge:**
   - Abra `chrome://extensions`, ative **Modo do desenvolvedor** e clique em **Carregar sem compactação** selecionando esta pasta (`extension/`).
3. **Firefox:**
   - Abra `about:debugging#/runtime/this-firefox`, clique em **Carregar extensão temporária** e selecione `extension/manifest.json`.
4. Abra o popup da extensão → aba **Conexão** → cole o token Bearer local → salve e clique em **Sincronizar favoritos**.
