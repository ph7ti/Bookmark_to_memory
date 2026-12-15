import { apiFetch, loadConfig, saveConfig } from "./api.js";

let activeTab = null;
let activeBookmarkId = null;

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

function wireTabs() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.tab;
      document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${target}`).classList.add("active");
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

async function loadActiveTab() {
  const infoEl = document.getElementById("current-tab-info");
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  activeTab = tab || null;
  if (!activeTab || !activeTab.url) {
    infoEl.textContent = "Nenhuma aba HTTP(S) ativa.";
    return;
  }
  infoEl.innerHTML = `<strong>${escapeHtml(activeTab.title || "")}</strong><br/>${escapeHtml(activeTab.url)}`;

  // Garante que a URL atual exista como favorito via delta se o usuário salvar/capturar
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
  document.getElementById("cfg-token").value = cfg.localToken;
  document.getElementById("cfg-profile").value = cfg.profileId;

  document.getElementById("config-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = document.getElementById("config-msg");
    try {
      await saveConfig({
        serviceUrl: document.getElementById("cfg-url").value.trim(),
        localToken: document.getElementById("cfg-token").value.trim(),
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

  document.getElementById("btn-sync-now").addEventListener("click", () => {
    const msg = document.getElementById("config-msg");
    msg.textContent = "Sincronizando árvore de favoritos...";
    chrome.runtime.sendMessage({ type: "SYNC_ALL_BOOKMARKS" }, (resp) => {
      if (resp && resp.ok) {
        const s = resp.summary;
        msg.textContent = `Sincronizado: ${s.created} novos, ${s.updated} atualizados (${s.total} lidos).`;
        void checkConnection();
      } else {
        msg.textContent = `Erro: ${(resp && resp.error) || "falha desconhecida"}`;
      }
    });
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  wireTabs();
  await initConfigForm();
  await checkConnection();
  document.getElementById("search-form").addEventListener("submit", runSearch);
  document.getElementById("eval-form").addEventListener("submit", saveEvaluation);
  document.getElementById("btn-manual-snap").addEventListener("click", captureManualTabSnapshot);
  document.getElementById("btn-refresh-roteiros").addEventListener("click", loadRoteiros);
  void runSearch();
});
