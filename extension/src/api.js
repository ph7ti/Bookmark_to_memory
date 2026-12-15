/**
 * Cliente HTTP fino para o serviço local Bookmark_to_memory (PROJECT.md §5, §7, §22).
 * - Autentica automaticamente via assinatura HMAC-SHA256 compartilhada (zero token manual).
 * - Nunca armazena base nem chaves de provedores de IA.
 * - Aceita loopback (127.0.0.1 / localhost) ou IPs privados de LAN (RFC1918).
 */

import { BUNDLED_CONFIG } from "./signing_config.js";

const DEFAULT_CONFIG = {
  serviceUrl: BUNDLED_CONFIG.serviceUrl || "http://127.0.0.1:8765",
  profileId: "chromium-default",
  profileKind: "chromium",
  profileLabel: "Chromium Desktop",
};

const ALLOWED_SERVICE_RE =
  /^http:\/\/(127\.0\.0\.1|localhost|10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})(:\d+)?$/i;

function toHex(buffer) {
  return Array.from(new Uint8Array(buffer))
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
}

async function signRequest(signingKey, method, pathAndQuery, timestamp, bodyText) {
  const enc = new TextEncoder();
  const bodyDigest = await crypto.subtle.digest("SHA-256", enc.encode(bodyText || ""));
  const bodyHex = toHex(bodyDigest);
  const canonical = `${method.toUpperCase()}\n${pathAndQuery}\n${timestamp}\n${bodyHex}`;

  const cryptoKey = await crypto.subtle.importKey(
    "raw",
    enc.encode(signingKey),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"]
  );
  const sigBuf = await crypto.subtle.sign("HMAC", cryptoKey, enc.encode(canonical));
  return toHex(sigBuf);
}

export function hasBundledSigningKey() {
  return Boolean(BUNDLED_CONFIG.signingKey && BUNDLED_CONFIG.signingKey.length >= 24);
}

export async function loadConfig() {
  const stored = await chrome.storage.local.get(Object.keys(DEFAULT_CONFIG));
  return { ...DEFAULT_CONFIG, ...stored };
}

export async function saveConfig(partial) {
  const merged = { ...(await loadConfig()), ...partial };
  const cleanUrl = merged.serviceUrl.replace(/\/+$/, "");
  if (!ALLOWED_SERVICE_RE.test(cleanUrl)) {
    throw new Error(
      "A URL do serviço deve apontar para loopback (127.0.0.1) ou IP privado da LAN (RFC1918)."
    );
  }
  merged.serviceUrl = cleanUrl;
  await chrome.storage.local.set(merged);
  return merged;
}

export async function apiFetch(path, options = {}) {
  const cfg = await loadConfig();
  if (!ALLOWED_SERVICE_RE.test(cfg.serviceUrl)) {
    throw new Error("URL do serviço fora de loopback/LAN privada.");
  }

  const method = (options.method || "GET").toUpperCase();
  const bodyText = typeof options.body === "string" ? options.body : "";
  const headers = {
    "Content-Type": "application/json",
    ...(options.headers || {}),
  };

  if (hasBundledSigningKey()) {
    const ts = String(Math.floor(Date.now() / 1000));
    const sig = await signRequest(BUNDLED_CONFIG.signingKey, method, path, ts, bodyText);
    headers["X-B2M-Timestamp"] = ts;
    headers["X-B2M-Signature"] = sig;
  }

  const resp = await fetch(`${cfg.serviceUrl}${path}`, {
    ...options,
    method,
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
