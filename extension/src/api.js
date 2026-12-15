/**
 * Cliente HTTP fino para o serviço local Bookmark_to_memory (PROJECT.md §5, §7, §18).
 * - Nunca armazena base nem chaves de provedores de IA.
 * - Comunica-se exclusivamente com loopback (127.0.0.1 / localhost).
 */

const DEFAULT_CONFIG = {
  serviceUrl: "http://127.0.0.1:8765",
  localToken: "",
  profileId: "chromium-default",
  profileKind: "chromium",
  profileLabel: "Chromium Desktop",
};

const LOOPBACK_RE = /^http:\/\/(127\.0\.0\.1|localhost)(:\d+)?$/i;

export async function loadConfig() {
  const stored = await chrome.storage.local.get(Object.keys(DEFAULT_CONFIG));
  return { ...DEFAULT_CONFIG, ...stored };
}

export async function saveConfig(partial) {
  const merged = { ...(await loadConfig()), ...partial };
  const cleanUrl = merged.serviceUrl.replace(/\/+$/, "");
  if (!LOOPBACK_RE.test(cleanUrl)) {
    throw new Error("A URL do serviço local deve apontar para http://127.0.0.1:<porta> ou localhost.");
  }
  merged.serviceUrl = cleanUrl;
  await chrome.storage.local.set(merged);
  return merged;
}

export async function apiFetch(path, options = {}) {
  const cfg = await loadConfig();
  if (!LOOPBACK_RE.test(cfg.serviceUrl)) {
    throw new Error("Serviço local configurado fora de loopback.");
  }

  const headers = {
    "Content-Type": "application/json",
    ...(options.headers || {}),
  };
  if (cfg.localToken) {
    headers["Authorization"] = `Bearer ${cfg.localToken}`;
  }

  const resp = await fetch(`${cfg.serviceUrl}${path}`, {
    ...options,
    headers,
  });

  if (!resp.ok) {
    let detail = `HTTP ${resp.status}`;
    try {
      const errBody = await resp.json();
      if (errBody && errBody.detail) detail = errBody.detail;
    } catch {
      // ignora corpo não JSON
    }
    throw new Error(detail);
  }
  return resp.json();
}
