/**
 * Service Worker MV3: lê árvore de favoritos e envia deltas idempotentes ao serviço local.
 * Não armazena base local e não executa chamadas de IA.
 */

import { apiFetch, loadConfig } from "./api.js";

function flattenBookmarkTree(nodes, parentPath = "", out = []) {
  for (const node of nodes) {
    const title = (node.title || "").trim();
    if (node.url) {
      out.push({
        browser_guid: String(node.id),
        url: node.url,
        title: title || node.url,
        folder_path: parentPath,
        browser_created_at: node.dateAdded
          ? new Date(node.dateAdded).toISOString()
          : null,
      });
    } else if (Array.isArray(node.children)) {
      const nextPath = title
        ? parentPath
          ? `${parentPath}/${title}`
          : title
        : parentPath;
      flattenBookmarkTree(node.children, nextPath, out);
    }
  }
  return out;
}

export async function syncAllBookmarks() {
  const cfg = await loadConfig();
  if (!cfg.localToken) {
    throw new Error("Configure o token Bearer do serviço local antes de sincronizar.");
  }
  const tree = await chrome.bookmarks.getTree();
  const items = flattenBookmarkTree(tree);
  if (items.length === 0) {
    return { created: 0, updated: 0, skipped: 0, total: 0 };
  }

  const CHUNK_SIZE = 200;
  let created = 0;
  let updated = 0;
  let skipped = 0;

  for (let i = 0; i < items.length; i += CHUNK_SIZE) {
    const chunk = items.slice(i, i + CHUNK_SIZE);
    const res = await apiFetch("/v1/bookmarks/deltas", {
      method: "POST",
      body: JSON.stringify({
        profile_id: cfg.profileId,
        profile_kind: cfg.profileKind,
        profile_label: cfg.profileLabel,
        items: chunk,
      }),
    });
    created += res.created || 0;
    updated += res.updated || 0;
    skipped += res.skipped || 0;
  }

  return { created, updated, skipped, total: items.length };
}

async function pushSingleDelta(node) {
  if (!node || !node.url) return;
  const cfg = await loadConfig();
  if (!cfg.localToken) return;
  try {
    await apiFetch("/v1/bookmarks/deltas", {
      method: "POST",
      body: JSON.stringify({
        profile_id: cfg.profileId,
        profile_kind: cfg.profileKind,
        profile_label: cfg.profileLabel,
        items: [
          {
            browser_guid: String(node.id),
            url: node.url,
            title: node.title || node.url,
            folder_path: "",
            browser_created_at: node.dateAdded
              ? new Date(node.dateAdded).toISOString()
              : null,
          },
        ],
      }),
    });
  } catch {
    // Serviço local pode estar offline; próxima sincronização completa reconcilia por GUID.
  }
}

chrome.bookmarks.onCreated.addListener((_id, bookmark) => {
  void pushSingleDelta(bookmark);
});

chrome.bookmarks.onChanged.addListener((id) => {
  chrome.bookmarks.get(id, (nodes) => {
    if (nodes && nodes[0]) void pushSingleDelta(nodes[0]);
  });
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (message && message.type === "SYNC_ALL_BOOKMARKS") {
    syncAllBookmarks()
      .then((summary) => sendResponse({ ok: true, summary }))
      .catch((err) => sendResponse({ ok: false, error: err.message }));
    return true;
  }
  return false;
});
