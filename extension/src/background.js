/**
 * Service Worker MV3: lê árvore de favoritos, suporta seleção por pasta e por URL,
 * e envia deltas idempotentes apenas dos favoritos autorizados ao serviço local.
 */

import { apiFetch, hasBundledSigningKey, loadConfig } from "./api.js";

const PREFS_KEY = "selectionPrefs";

async function loadSelectionPrefs() {
  const stored = await chrome.storage.local.get([PREFS_KEY]);
  return (
    stored[PREFS_KEY] || {
      selectedFolderId: "",
      includeSubfolders: true,
      allowedFolderIds: [],
      excludedUrls: [],
    }
  );
}

function collectFolders(nodes, parentPath = "", out = []) {
  for (const node of nodes) {
    if (!node.url && Array.isArray(node.children)) {
      const title = (node.title || "").trim();
      const currentPath = title
        ? parentPath
          ? `${parentPath}/${title}`
          : title
        : parentPath;

      const directLinks = node.children.filter((c) => Boolean(c.url));
      const allLinks = flattenBookmarkTree(node.children, currentPath, []);

      if (title) {
        out.push({
          id: String(node.id),
          title,
          path: currentPath,
          directCount: directLinks.length,
          totalCount: allLinks.length,
        });
      }
      collectFolders(node.children, currentPath, out);
    }
  }
  return out;
}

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

function findNodeById(nodes, targetId, parentPath = "") {
  for (const node of nodes) {
    const title = (node.title || "").trim();
    const currentPath = title
      ? parentPath
        ? `${parentPath}/${title}`
        : title
      : parentPath;
    if (String(node.id) === String(targetId)) {
      return { node, path: currentPath };
    }
    if (Array.isArray(node.children)) {
      const found = findNodeById(node.children, targetId, currentPath);
      if (found) return found;
    }
  }
  return null;
}

export async function listBookmarkFolders() {
  const tree = await chrome.bookmarks.getTree();
  return collectFolders(tree);
}

export async function listBookmarksInFolder(folderId, includeSubfolders = true) {
  const tree = await chrome.bookmarks.getTree();
  if (!folderId) {
    return flattenBookmarkTree(tree);
  }
  const found = findNodeById(tree, folderId);
  if (!found || !Array.isArray(found.node.children)) {
    return [];
  }
  if (includeSubfolders) {
    return flattenBookmarkTree(found.node.children, found.path);
  }
  return found.node.children
    .filter((c) => Boolean(c.url))
    .map((c) => ({
      browser_guid: String(c.id),
      url: c.url,
      title: (c.title || "").trim() || c.url,
      folder_path: found.path,
      browser_created_at: c.dateAdded ? new Date(c.dateAdded).toISOString() : null,
    }));
}

export async function syncSelectedBookmarks(items) {
  const cfg = await loadConfig();
  if (!hasBundledSigningKey()) {
    throw new Error("Extensão sem chave HMAC embutida. Abra o app desktop para parear automaticamente.");
  }
  if (!items || items.length === 0) {
    return { created: 0, updated: 0, skipped: 0, total: 0, bookmarkIds: [] };
  }

  const CHUNK_SIZE = 200;
  let created = 0;
  let updated = 0;
  let skipped = 0;
  const bookmarkIds = [];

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
    for (const item of res.items || []) {
      if (item.bookmark_id) bookmarkIds.push(item.bookmark_id);
    }
  }

  return { created, updated, skipped, total: items.length, bookmarkIds };
}

export async function syncAllBookmarks() {
  const tree = await chrome.bookmarks.getTree();
  const items = flattenBookmarkTree(tree);
  return syncSelectedBookmarks(items);
}

async function pushSingleDeltaIfAllowed(node) {
  if (!node || !node.url) return;
  if (!hasBundledSigningKey()) return;
  const cfg = await loadConfig();

  const prefs = await loadSelectionPrefs();
  if (
    Array.isArray(prefs.allowedFolderIds) &&
    prefs.allowedFolderIds.length > 0 &&
    !prefs.allowedFolderIds.includes(String(node.parentId || ""))
  ) {
    return;
  }
  if (Array.isArray(prefs.excludedUrls) && prefs.excludedUrls.includes(node.url)) {
    return;
  }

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
    // Serviço local offline; próxima sincronização reconcilia por GUID.
  }
}

chrome.bookmarks.onCreated.addListener((_id, bookmark) => {
  void pushSingleDeltaIfAllowed(bookmark);
});

chrome.bookmarks.onChanged.addListener((id) => {
  chrome.bookmarks.get(id, (nodes) => {
    if (nodes && nodes[0]) void pushSingleDeltaIfAllowed(nodes[0]);
  });
});

chrome.runtime.onMessage.addListener((message, _sender, sendResponse) => {
  if (!message || !message.type) return false;

  if (message.type === "SYNC_ALL_BOOKMARKS") {
    syncAllBookmarks()
      .then((summary) => sendResponse({ ok: true, summary }))
      .catch((err) => sendResponse({ ok: false, error: err.message }));
    return true;
  }
  if (message.type === "LIST_FOLDERS") {
    listBookmarkFolders()
      .then((folders) => sendResponse({ ok: true, folders }))
      .catch((err) => sendResponse({ ok: false, error: err.message }));
    return true;
  }
  if (message.type === "LIST_FOLDER_BOOKMARKS") {
    listBookmarksInFolder(message.folderId || "", message.includeSubfolders !== false)
      .then((items) => sendResponse({ ok: true, items }))
      .catch((err) => sendResponse({ ok: false, error: err.message }));
    return true;
  }
  if (message.type === "SYNC_SELECTED_BOOKMARKS") {
    syncSelectedBookmarks(message.items || [])
      .then((summary) => sendResponse({ ok: true, summary }))
      .catch((err) => sendResponse({ ok: false, error: err.message }));
    return true;
  }
  return false;
});
