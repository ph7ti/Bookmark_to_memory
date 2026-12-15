import { apiFetch, hasBundledSigningKey, loadConfig, saveConfig } from "./api.js";

const PREFS_KEY = "selectionPrefs";

let activeTab = null;
let activeBookmarkId = null;
let folderItems = [];
let excludedUrlSet = new Set();

function sendBg(message) {
  return new Promise((resolve) => {
    chrome.runtime.sendMessage(message, (resp) => resolve(resp || { ok: false }));
  });
}

function setStatusBadge(online, text) {
  const el = document.getElementById("conn-badge");
  el.textContent = text;
  el.className = `badge ${online ? "badge-ok" : "badge-muted"}`;
}

function escapeHtml(str) {
  return String(str || "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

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

async function saveSelectionPrefs(partial) {
  const current = await loadSelectionPrefs();
  const next = { ...current, ...partial };
  await chrome.storage.local.set({ [PREFS_KEY]: next });
  return next;
}

function wireTabs() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${target}`).classList.add("active");
      if (target === "select") void loadFoldersAndItems();
      if (target === "search") void runSearch();
      if (target === "roteiros") void loadRoteiros();
      if (target === "curate") void loadActiveTab();
      if (target === "config") void loadAIRouting();
    });
  });
}

async function checkConnection() {
  try {
    const st = await apiFetch("/v1/status");
    setStatusBadge(true, `online (${st.stats.bookmarks} favs)`);
  } catch {
    setStatusBadge(false, "offline / token");
  }
}

/* ---------- Aba 1: Selecionar pasta e URLs ---------- */

function getFilteredFolderItems() {
  const filter = (document.getElementById("url-filter").value || "").trim().toLowerCase();
  if (!filter) return folderItems;
  return folderItems.filter(
    (it) =>
      (it.title || "").toLowerCase().includes(filter) ||
      (it.url || "").toLowerCase().includes(filter) ||
      (it.folder_path || "").toLowerCase().includes(filter)
  );
}

function getSelectedItems() {
  return folderItems.filter((it) => !excludedUrlSet.has(it.url));
}

function updateSelectCounter() {
  const selectedCount = getSelectedItems().length;
  const counter = document.getElementById("select-counter");
  counter.textContent = `${selectedCount} / ${folderItems.length} selecionados`;
  counter.className = `badge ${selectedCount > 0 ? "badge-ok" : "badge-muted"}`;
}

function renderFolderUrlList() {
  const container = document.getElementById("folder-url-list");
  const visible = getFilteredFolderItems();
  if (visible.length === 0) {
    container.innerHTML = "<div class='hint'>Nenhuma URL nesta pasta / filtro.</div>";
    updateSelectCounter();
    return;
  }

  container.innerHTML = visible
    .map((it, idx) => {
      const checked = !excludedUrlSet.has(it.url);
      return `
      <label class="url-item ${checked ? "" : "unchecked"}" data-url="${escapeHtml(it.url)}">
        <input type="checkbox" class="url-chk" data-idx="${idx}" ${checked ? "checked" : ""} />
        <div class="url-info">
          <div class="url-title">${escapeHtml(it.title)}</div>
          <div class="url-sub">${escapeHtml(it.url)}</div>
        </div>
      </label>`;
    })
    .join("");

  container.querySelectorAll(".url-item").forEach((row) => {
    const chk = row.querySelector(".url-chk");
    const url = row.dataset.url;
    chk.addEventListener("change", async () => {
      if (chk.checked) {
        excludedUrlSet.delete(url);
        row.classList.remove("unchecked");
      } else {
        excludedUrlSet.add(url);
        row.classList.add("unchecked");
      }
      updateSelectCounter();
      await saveSelectionPrefs({ excludedUrls: Array.from(excludedUrlSet) });
    });
  });

  updateSelectCounter();
}

async function loadFolderBookmarks() {
  const folderId = document.getElementById("folder-select").value;
  const includeSub = document.getElementById("chk-subfolders").checked;
  const resp = await sendBg({
    type: "LIST_FOLDER_BOOKMARKS",
    folderId,
    includeSubfolders: includeSub,
  });
  folderItems = resp.ok ? resp.items || [] : [];
  renderFolderUrlList();
  await saveSelectionPrefs({
    selectedFolderId: folderId,
    includeSubfolders: includeSub,
    allowedFolderIds: folderId ? [folderId] : [],
  });
}

async function loadFoldersAndItems() {
  const prefs = await loadSelectionPrefs();
  excludedUrlSet = new Set(prefs.excludedUrls || []);
  document.getElementById("chk-subfolders").checked = prefs.includeSubfolders !== false;

  const resp = await sendBg({ type: "LIST_FOLDERS" });
  const folders = resp.ok ? resp.folders || [] : [];
  const sel = document.getElementById("folder-select");
  const totalAll = folders.reduce((acc, f) => acc + (f.directCount || 0), 0);
  sel.innerHTML = [
    `<option value="">Todas as pastas (${totalAll})</option>`,
    ...folders.map(
      (f) =>
        `<option value="${escapeHtml(f.id)}">${escapeHtml(f.path)} (${f.totalCount})</option>`
    ),
  ].join("");

  if (prefs.selectedFolderId && folders.some((f) => f.id === prefs.selectedFolderId)) {
    sel.value = prefs.selectedFolderId;
  }
  await loadFolderBookmarks();
}

async function syncOrExtractSelected(shouldProcess) {
  const msg = document.getElementById("select-msg");
  const selected = getSelectedItems();
  if (selected.length === 0) {
    msg.textContent = "Marque ao menos uma URL antes de continuar.";
    return;
  }

  msg.textContent = `Sincronizando ${selected.length} URL(s) selecionada(s)...`;
  const resp = await sendBg({ type: "SYNC_SELECTED_BOOKMARKS", items: selected });
  if (!resp.ok) {
    msg.textContent = `Erro: ${resp.error || "falha ao sincronizar"}`;
    return;
  }

  const s = resp.summary;
  if (!shouldProcess) {
    msg.textContent = `Sincronizado: ${s.created} novos, ${s.updated} atualizados.`;
    await checkConnection();
    return;
  }

  const runCatalog = document.getElementById("chk-run-catalog").checked;
  msg.textContent = `Extraindo ${s.bookmarkIds.length} favorito(s) no serviço local...`;
  try {
    const proc = await apiFetch("/v1/bookmarks/process", {
      method: "POST",
      body: JSON.stringify({
        bookmark_ids: s.bookmarkIds,
        capture: true,
        extract: true,
        run_catalog: runCatalog,
      }),
    });
    const extra = runCatalog
      ? ` | Catálogo IA: ${proc.cataloged} ok, ${proc.discarded_login} login`
      : "";
    msg.textContent = `Concluído: ${proc.captured} capturado(s), ${proc.extracted} extraído(s)${extra}.`;
    await checkConnection();
  } catch (err) {
    msg.textContent = `Erro na extração: ${err.message}`;
  }
}

/* ---------- Aba 2: Consulta ---------- */

async function runSearch(e) {
  if (e) e.preventDefault();
  const q = document.getElementById("search-q").value.trim();
  const mode = document.getElementById("search-mode").value;
  const container = document.getElementById("search-results");
  container.textContent = "Consultando...";

  try {
    const params = new URLSearchParams({ mode, limit: "20" });
    if (q) params.set("q", q);
    const data = await apiFetch(`/v1/search?${params.toString()}`);
    if (!data.hits || data.hits.length === 0) {
      container.innerHTML = "<div class='hint'>Nenhum resultado encontrado.</div>";
      return;
    }
    container.innerHTML = data.hits
      .map(
        (h) => `
      <div class="card">
        <a class="card-title" href="${escapeHtml(h.normalized_url)}" target="_blank" rel="noreferrer">
          ${escapeHtml(h.title)}
        </a>
        <div class="card-meta">
          ${escapeHtml(h.privacy_class)} · ${escapeHtml(h.capture_status)}
          ${h.topics && h.topics.length ? " · " + escapeHtml(h.topics.join(", ")) : ""}
        </div>
        <div class="card-snippet">${escapeHtml((h.snippet || "").slice(0, 180))}</div>
      </div>`
      )
      .join("");
  } catch (err) {
    container.innerHTML = `<div class="status-msg">Erro: ${escapeHtml(err.message)}</div>`;
  }
}

/* ---------- Aba 3: Aba Atual ---------- */

async function loadActiveTab() {
  const infoEl = document.getElementById("current-tab-info");
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  activeTab = tab || null;
  if (!activeTab || !activeTab.url) {
    infoEl.textContent = "Nenhuma aba HTTP(S) ativa.";
    return;
  }
  infoEl.innerHTML = `<strong>${escapeHtml(activeTab.title || "")}</strong><br/>${escapeHtml(activeTab.url)}`;

  try {
    const cfg = await loadConfig();
    const res = await apiFetch("/v1/bookmarks/deltas", {
      method: "POST",
      body: JSON.stringify({
        profile_id: cfg.profileId,
        profile_kind: cfg.profileKind,
        profile_label: cfg.profileLabel,
        items: [
          {
            browser_guid: `tab_${activeTab.id}_${Date.now()}`,
            url: activeTab.url,
            title: activeTab.title || activeTab.url,
            folder_path: "Curadoria Manual",
          },
        ],
      }),
    });
    if (res.items && res.items[0]) {
      activeBookmarkId = res.items[0].bookmark_id;
    }
  } catch {
    activeBookmarkId = null;
  }
}

async function saveEvaluation(e) {
  e.preventDefault();
  const msg = document.getElementById("curate-msg");
  if (!activeBookmarkId) {
    msg.textContent = "Conecte-se ao serviço local primeiro.";
    return;
  }
  const why = document.getElementById("eval-why").value.trim();
  const confRaw = document.getElementById("eval-conf").value.trim();
  const notes = document.getElementById("eval-notes").value.trim();
  const topicSlug = document.getElementById("eval-topic").value.trim();

  try {
    await apiFetch(`/v1/bookmarks/${activeBookmarkId}/evaluation`, {
      method: "PUT",
      body: JSON.stringify({
        why_saved: why,
        confidence_level: confRaw ? Number(confRaw) : null,
        still_relevant: true,
        personal_notes: notes,
        source_origin: "extension",
      }),
    });
    if (topicSlug) {
      await apiFetch("/v1/topics", {
        method: "POST",
        body: JSON.stringify({ name: topicSlug }),
      });
      await apiFetch(`/v1/bookmarks/${activeBookmarkId}/topics`, {
        method: "POST",
        body: JSON.stringify({ topic_slug: topicSlug }),
      });
    }
    msg.textContent = "Avaliação humana salva com sucesso no SQLite.";
  } catch (err) {
    msg.textContent = `Erro: ${err.message}`;
  }
}

async function captureManualTabSnapshot() {
  const msg = document.getElementById("curate-msg");
  if (!activeTab || !activeTab.id || !activeBookmarkId) {
    msg.textContent = "Aba ativa não vinculada ao serviço local.";
    return;
  }
  msg.textContent = "Capturando HTML da aba atual (ação explícita)...";
  try {
    const [{ result: html }] = await chrome.scripting.executeScript({
      target: { tabId: activeTab.id },
      func: () => document.documentElement.outerHTML,
    });
    const res = await apiFetch(`/v1/bookmarks/${activeBookmarkId}/snapshot-manual`, {
      method: "POST",
      body: JSON.stringify({
        html,
        final_url: activeTab.url,
      }),
    });
    msg.textContent = `Snapshot manual salvo (SHA-256 ${res.content_sha256.slice(0, 12)}).`;
  } catch (err) {
    msg.textContent = `Erro ao capturar aba: ${err.message}`;
  }
}

/* ---------- Aba 4: Roteiros ---------- */

async function loadRoteiros() {
  const container = document.getElementById("roteiros-list");
  container.textContent = "Carregando roteiros...";
  try {
    const data = await apiFetch("/v1/roteiros");
    if (!data.roteiros || data.roteiros.length === 0) {
      container.innerHTML = "<div class='hint'>Nenhum roteiro cadastrado.</div>";
      return;
    }
    container.innerHTML = data.roteiros
      .map(
        (r) => `
      <div class="card">
        <div class="card-title">${escapeHtml(r.title)} (v${r.current_version})</div>
        <div class="card-meta">
          <code>${escapeHtml(r.roteiro_id)}</code> ·
          confiança: <strong>${escapeHtml(r.trust_state)}</strong> ·
          relatórios: ${r.report_count}
        </div>
        ${
          r.trust_state === "sintetizado"
            ? `<button class="btn-review" data-id="${escapeHtml(r.roteiro_id)}">Marcar como revisado</button>`
            : ""
        }
      </div>`
      )
      .join("");

    container.querySelectorAll(".btn-review").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await apiFetch(`/v1/roteiros/${btn.dataset.id}/review`, { method: "POST" });
        void loadRoteiros();
      });
    });
  } catch (err) {
    container.innerHTML = `<div class="status-msg">Erro: ${escapeHtml(err.message)}</div>`;
  }
}

/* ---------- Aba 5: Conexão e Roteamento de IA ---------- */

async function loadAIRouting() {
  const msg = document.getElementById("routing-msg");
  const selects = {
    catalog: document.getElementById("route-catalog"),
    synthesis: document.getElementById("route-synthesis"),
    roteiro: document.getElementById("route-roteiro"),
  };
  try {
    const data = await apiFetch("/v1/ai/routing");
    const profiles = data.profiles || [];
    const routing = data.routing || {};
    for (const [task, sel] of Object.entries(selects)) {
      const options = ['<option value="">(não configurado)</option>'].concat(
        profiles.map(
          (p) =>
            `<option value="${escapeHtml(p.id)}">${escapeHtml(p.id)} — ${escapeHtml(p.model)} (${escapeHtml(p.tier)})</option>`
        )
      );
      sel.innerHTML = options.join("");
      if (routing[task]) sel.value = routing[task];
    }
    msg.textContent =
      profiles.length === 0
        ? "Cadastre perfis no serviço local com 'b2m ai add-profile'."
        : "";
  } catch {
    msg.textContent = "Conecte-se ao serviço local para listar perfis de IA.";
  }
}

async function saveAIRouting(e) {
  e.preventDefault();
  const msg = document.getElementById("routing-msg");
  const payload = {};
  const c = document.getElementById("route-catalog").value;
  const s = document.getElementById("route-synthesis").value;
  const r = document.getElementById("route-roteiro").value;
  if (c) payload.catalog = c;
  if (s) payload.synthesis = s;
  if (r) payload.roteiro = r;
  try {
    await apiFetch("/v1/ai/routing", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    msg.textContent = "Roteamento de IA atualizado no serviço local.";
  } catch (err) {
    msg.textContent = `Erro: ${err.message}`;
  }
}

async function initConfigForm() {
  const cfg = await loadConfig();
  document.getElementById("cfg-url").value = cfg.serviceUrl;
  document.getElementById("cfg-profile").value = cfg.profileId;
  const hmacEl = document.getElementById("hmac-status");
  if (hasBundledSigningKey()) {
    hmacEl.innerHTML =
      "<strong>Assinatura HMAC compartilhada ativa</strong> — pareamento automático com o app desktop (sem token manual).";
  } else {
    hmacEl.innerHTML =
      "<strong>Chave HMAC ausente</strong> — carregue a pasta da extensão gerada pelo app desktop.";
  }

  document.getElementById("config-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = document.getElementById("config-msg");
    try {
      await saveConfig({
        serviceUrl: document.getElementById("cfg-url").value.trim(),
        profileId: document.getElementById("cfg-profile").value.trim() || "chromium-default",
      });
      msg.textContent = "Configuração salva. Testando conexão...";
      await checkConnection();
      await loadAIRouting();
    } catch (err) {
      msg.textContent = `Erro: ${err.message}`;
    }
  });

  document.getElementById("routing-form").addEventListener("submit", saveAIRouting);

  document.getElementById("btn-sync-now").addEventListener("click", async () => {
    const msg = document.getElementById("config-msg");
    msg.textContent = "Sincronizando árvore completa de favoritos...";
    const resp = await sendBg({ type: "SYNC_ALL_BOOKMARKS" });
    if (resp.ok) {
      const s = resp.summary;
      msg.textContent = `Sincronizado: ${s.created} novos, ${s.updated} atualizados (${s.total} lidos).`;
      await checkConnection();
    } else {
      msg.textContent = `Erro: ${resp.error || "falha desconhecida"}`;
    }
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  wireTabs();
  await initConfigForm();
  await checkConnection();
  await loadFoldersAndItems();

  document.getElementById("folder-select").addEventListener("change", () => void loadFolderBookmarks());
  document.getElementById("chk-subfolders").addEventListener("change", () => void loadFolderBookmarks());
  document.getElementById("url-filter").addEventListener("input", () => renderFolderUrlList());
  document.getElementById("btn-check-all").addEventListener("click", async () => {
    for (const it of getFilteredFolderItems()) excludedUrlSet.delete(it.url);
    renderFolderUrlList();
    await saveSelectionPrefs({ excludedUrls: Array.from(excludedUrlSet) });
  });
  document.getElementById("btn-uncheck-all").addEventListener("click", async () => {
    for (const it of getFilteredFolderItems()) excludedUrlSet.add(it.url);
    renderFolderUrlList();
    await saveSelectionPrefs({ excludedUrls: Array.from(excludedUrlSet) });
  });
  document.getElementById("btn-sync-selected").addEventListener("click", () => void syncOrExtractSelected(false));
  document.getElementById("btn-extract-selected").addEventListener("click", () => void syncOrExtractSelected(true));

  document.getElementById("search-form").addEventListener("submit", runSearch);
  document.getElementById("eval-form").addEventListener("submit", saveEvaluation);
  document.getElementById("btn-manual-snap").addEventListener("click", captureManualTabSnapshot);
  document.getElementById("btn-refresh-roteiros").addEventListener("click", loadRoteiros);
});
