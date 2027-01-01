"use strict";

const state = {
  lastLogId: 0,
  pollTimer: null,
  envFields: [],
  clearSecrets: new Set(),
  feeds: [],
  whitelist: [],
  blacklist: [],
  deferredItems: [],
  simTimer: null,
};

function escapeHtml(raw) {
  return String(raw ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function safeHttpUrl(raw) {
  try {
    const parsed = new URL(String(raw || ""));
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? parsed.href : null;
  } catch {
    return null;
  }
}

function showToast(message, kind = "ok") {
  const area = document.getElementById("toast-area");
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = message;
  area.appendChild(el);
  setTimeout(() => el.remove(), 4500);
}

function confirmDestructiveAction({ title, description, confirmLabel, trigger = document.activeElement }) {
  const modal = document.getElementById("confirm-modal");
  const titleNode = document.getElementById("confirm-title");
  const descriptionNode = document.getElementById("confirm-description");
  const cancelButton = document.getElementById("confirm-cancel");
  const confirmButton = document.getElementById("confirm-accept");

  titleNode.textContent = title;
  descriptionNode.textContent = description;
  confirmButton.textContent = confirmLabel;
  modal.classList.remove("hidden");
  modal.setAttribute("aria-hidden", "false");

  return new Promise((resolve) => {
    const finish = (confirmed) => {
      modal.classList.add("hidden");
      modal.setAttribute("aria-hidden", "true");
      modal.removeEventListener("keydown", handleKeydown);
      cancelButton.removeEventListener("click", handleCancel);
      confirmButton.removeEventListener("click", handleConfirm);
      document.getElementById("confirm-backdrop").removeEventListener("click", handleCancel);
      if (trigger?.isConnected) trigger.focus();
      resolve(confirmed);
    };
    const handleCancel = () => finish(false);
    const handleConfirm = () => finish(true);
    const handleKeydown = (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        finish(false);
        return;
      }
      if (event.key !== "Tab") return;

      const focusControls = [cancelButton, confirmButton];
      if (!focusControls.includes(document.activeElement)) {
        event.preventDefault();
        cancelButton.focus();
      } else if (event.shiftKey && document.activeElement === cancelButton) {
        event.preventDefault();
        confirmButton.focus();
      } else if (!event.shiftKey && document.activeElement === confirmButton) {
        event.preventDefault();
        cancelButton.focus();
      }
    };

    cancelButton.addEventListener("click", handleCancel);
    confirmButton.addEventListener("click", handleConfirm);
    document.getElementById("confirm-backdrop").addEventListener("click", handleCancel);
    modal.addEventListener("keydown", handleKeydown);
    cancelButton.focus();
  });
}

async function runButtonAction(button, loadingLabel, action, relatedButtons = [], focusFallback = null) {
  if (!button || button.disabled || button.getAttribute("aria-busy") === "true") return;

  const controls = [...new Set([button, ...relatedButtons].filter(Boolean))];
  const disabledBefore = controls.map((control) => control.disabled);
  const originalMarkup = button.innerHTML;
  const status = document.getElementById("action-status");
  const spinner = document.createElement("span");
  spinner.className = "button-spinner";
  spinner.setAttribute("aria-hidden", "true");
  const label = document.createElement("span");
  label.textContent = loadingLabel;

  controls.forEach((control) => { control.disabled = true; });
  button.setAttribute("aria-busy", "true");
  button.replaceChildren(spinner, label);
  status.textContent = loadingLabel;
  status.focus();

  try {
    return await action();
  } finally {
    button.innerHTML = originalMarkup;
    button.removeAttribute("aria-busy");
    controls.forEach((control, index) => { control.disabled = disabledBefore[index]; });
    status.textContent = "";
    const restoreFocus = button.isConnected ? button : focusFallback;
    if (document.activeElement === status && restoreFocus?.isConnected) restoreFocus.focus();
  }
}

async function apiJson(url, options = {}) {
  const opts = {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  };
  const resp = await fetch(url, opts);
  let data = {};
  try {
    data = await resp.json();
  } catch {
    data = {};
  }
  if (!resp.ok) {
    const detail = typeof data.detail === "string"
      ? data.detail
      : Array.isArray(data.detail)
        ? data.detail.map((d) => d.msg || JSON.stringify(d)).join("; ")
        : `HTTP ${resp.status}`;
    throw new Error(detail);
  }
  return data;
}

/* ==================== NAVEGAÇÃO POR ABAS ==================== */
const panelTabs = Array.from(document.querySelectorAll(".tab-btn"));
const tabPanels = Array.from(document.querySelectorAll(".tab-panel"));

function activatePanelTab(button, moveFocus = false) {
  const selectedTab = button.dataset.tab;
  panelTabs.forEach((tabButton) => {
    const active = tabButton === button;
    tabButton.classList.toggle("active", active);
    tabButton.setAttribute("aria-selected", String(active));
    tabButton.tabIndex = active ? 0 : -1;
  });
  tabPanels.forEach((panel) => {
    const active = panel.id === `tab-${selectedTab}`;
    panel.classList.toggle("active", active);
    panel.hidden = !active;
  });
  document.querySelectorAll(".tab-group").forEach((group) => {
    group.classList.toggle("active", group.contains(button));
  });
  if (moveFocus) button.focus();
  if (selectedTab === "decidir") loadDeferred();
}

document.querySelectorAll(".tab-btn, .integration-shortcut").forEach((button) => {
  if (button.classList.contains("integration-shortcut")) {
    button.addEventListener("click", () => {
      const targetTab = panelTabs.find((tabButton) => tabButton.dataset.tab === button.dataset.tab);
      if (targetTab) activatePanelTab(targetTab);
    });
    return;
  }

  const index = panelTabs.indexOf(button);
  button.addEventListener("click", () => activatePanelTab(button));
  button.addEventListener("keydown", (event) => {
    let nextIndex = index;
    if (event.key === "ArrowDown" || event.key === "ArrowRight") {
      nextIndex = (index + 1) % panelTabs.length;
    } else if (event.key === "ArrowUp" || event.key === "ArrowLeft") {
      nextIndex = (index - 1 + panelTabs.length) % panelTabs.length;
    } else if (event.key === "Home") {
      nextIndex = 0;
    } else if (event.key === "End") {
      nextIndex = panelTabs.length - 1;
    } else {
      return;
    }

    event.preventDefault();
    activatePanelTab(panelTabs[nextIndex], true);
  });
});

/* ==================== ABA 1: PAINEL (2 MODOS + LOGS + HISTÓRICO) ==================== */
function updatePipelineBanner(pipeline) {
  const badge = document.getElementById("pipeline-status-badge");
  const btnSim = document.getElementById("btn-run-sim");
  const btnReal = document.getElementById("btn-run-real");
  const banner = document.getElementById("pipeline-last-result");

  const running = Boolean(pipeline.running);
  btnSim.disabled = running;
  btnReal.disabled = running;
  btnReal.textContent = !running
    ? "Executar Modo Real"
    : pipeline.status === "queued"
      ? "Na fila..."
      : "Executando...";

  const statusMap = {
    idle: ["badge-neutral", "Ocioso"],
    queued: ["badge-warn", "Na fila"],
    busy: ["badge-warn", "Ocupado"],
    running: ["badge-warn", "Executando"],
    success: ["badge-ok", "Concluído"],
    error: ["badge-err", "Falhou"],
  };
  const [cls, label] = statusMap[pipeline.status] || statusMap.idle;
  badge.className = `badge ${cls}`;
  badge.textContent = label;

  if (pipeline.last_message && pipeline.status !== "idle") {
    banner.classList.remove("hidden", "ok", "err");
    if (pipeline.status === "success") banner.classList.add("ok");
    if (pipeline.status === "error") banner.classList.add("err");

    banner.innerHTML = "";
    const span = document.createElement("span");
    span.textContent = pipeline.last_message;
    banner.appendChild(span);

    if (pipeline.last_output_file && pipeline.status === "success") {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-xs btn-secondary";
      btn.style.marginLeft = "10px";
      btn.textContent = "Abrir rascunho";
      btn.addEventListener("click", () => openOutputModal(pipeline.last_output_file));
      banner.appendChild(btn);
    }
  }

  ensurePipelinePolling(pipeline);
}

function renderSimulationPreview(res) {
  const card = document.getElementById("sim-preview-card");
  const meta = document.getElementById("sim-preview-meta");
  const body = document.getElementById("sim-preview-body");

  card.classList.remove("hidden");
  if (!res.draft) {
    meta.textContent = `${res.scanned_feeds ?? 0} feed(s), ${res.scanned_items ?? 0} item(ns) — nenhum aprovado.`;
    body.textContent = res.message || "Nenhum artigo aprovado.";
    return;
  }
  const art = res.selected_article || {};
  const matched = (res.filter?.matched_whitelist || []).join(", ") || "—";
  meta.textContent = `Fonte: ${art.source || art.dominio || "RSS"} • Whitelist: ${matched} • ${res.matched_items}/${res.scanned_items} aprovado(s) • Sem escrita no SQLite/disco`;
  body.textContent = `# ${res.draft.titulo}\n\n${res.draft.post_text}`;
}

function renderDashboardData(data) {
  updatePipelineBanner(data.pipeline);

  const s = data.stats || {};
  document.getElementById("sqlite-stats-line").textContent =
    `Artigos: ${s.articles_total ?? 0} (${s.articles_pending ?? 0} pendentes, ${s.articles_processed ?? 0} processados, ` +
    `${s.articles_skipped ?? 0} pulados, ${s.articles_error ?? 0} erros) • Posts: ${s.posts_total ?? 0} ` +
    `(${s.posts_awaiting_telegram ?? 0} no Telegram, ${s.posts_deferred ?? 0} decidir depois, ${s.posts_published ?? 0} publicados)`;

  const defBadge = document.getElementById("badge-deferred-count");
  const defCount = Number(s.posts_deferred ?? 0);
  defBadge.textContent = String(defCount);
  defBadge.classList.toggle("hidden", defCount === 0);

  const tbodyPosts = document.getElementById("tbody-posts");
  if (!data.posts || data.posts.length === 0) {
    tbodyPosts.innerHTML = '<tr><td colspan="7" class="muted">Nenhum post registrado no SQLite ainda.</td></tr>';
  } else {
    tbodyPosts.innerHTML = data.posts
      .map((p) => {
        const fileName = (p.output_path || "").split(/[\\/]/).pop();
        const canOpen = Boolean(fileName) && !["published", "rejected"].includes(p.status);
        const preflightBadge = p.preflight_ok
          ? '<span class="badge badge-ok">Liberado</span>'
          : '<span class="badge badge-err">Bloqueado</span>';
        const statusCls =
          p.status === "published" ? "badge-ok"
          : p.status === "rejected" ? "badge-err"
          : ["awaiting_telegram", "deferred", "ready"].includes(p.status) ? "badge-warn"
          : "badge-neutral";
        return `<tr>
          <td class="mono-meta">#${escapeHtml(p.id)}</td>
          <td>${escapeHtml(p.titulo)}</td>
          <td>${escapeHtml(p.article_source || "—")}</td>
          <td><span class="badge ${statusCls}">${escapeHtml(p.status)}</span></td>
          <td>${preflightBadge}</td>
          <td class="mono-meta">${escapeHtml(p.created_at)}</td>
          <td>${canOpen ? `<button class="btn btn-xs btn-ghost" data-view-post="${escapeHtml(fileName)}">Ver .md</button>` : "—"}</td>
        </tr>`;
      })
      .join("");
    tbodyPosts.querySelectorAll("[data-view-post]").forEach((btn) => {
      btn.addEventListener("click", () => openOutputModal(btn.dataset.viewPost));
    });
  }

  const tbodyArticles = document.getElementById("tbody-articles");
  if (!data.articles || data.articles.length === 0) {
    tbodyArticles.innerHTML = '<tr><td colspan="6" class="muted">Nenhum artigo ingerido no SQLite ainda.</td></tr>';
  } else {
    tbodyArticles.innerHTML = data.articles
      .map((a) => {
        const safeUrl = safeHttpUrl(a.url);
        const titleCell = safeUrl
          ? `<a href="${escapeHtml(safeUrl)}" target="_blank" rel="noopener noreferrer" style="color: var(--text)">${escapeHtml(a.title)}</a>`
          : escapeHtml(a.title);
        const viralScore = Number(a.viral_score);
        const scoreLabel = Number.isFinite(viralScore) ? viralScore.toFixed(1) : "0.0";
        const signals = (() => {
          try { return JSON.parse(a.viral_signals_json || "{}"); } catch { return {}; }
        })();
        const hnScore = Math.max(0, Number(signals.hn_score) || 0);
        const hnComments = Math.max(0, Number(signals.hn_comments) || 0);
        const scoreTitle = signals.hn_item_id
          ? `Hacker News: ${hnScore} pontos, ${hnComments} comentários`
          : "Sem match no Hacker News";
        return `<tr>
        <td class="mono-meta">#${escapeHtml(a.id)}</td>
        <td>${titleCell}</td>
        <td>${escapeHtml(a.source || "—")}</td>
        <td title="${escapeHtml(scoreTitle)}"><span class="badge badge-neutral">${scoreLabel}/100</span></td>
        <td><span class="badge badge-neutral">${escapeHtml(a.status)}</span></td>
        <td class="mono-meta">${escapeHtml(a.created_at)}</td>
      </tr>`;
      })
      .join("");
  }
}

async function loadDashboard() {
  try {
    const data = await apiJson("/api/dashboard");
    renderDashboardData(data);
    if (data.pipeline.running && data.pipeline.poll_logs !== false) startLogPolling();
  } catch (err) {
    showToast(`Erro ao carregar painel: ${err.message}`, "err");
  }
}

function appendLogEntries(entries) {
  if (!entries || entries.length === 0) return;
  const box = document.getElementById("log-console");
  const empty = box.querySelector(".log-empty");
  if (empty) empty.remove();

  for (const entry of entries) {
    state.lastLogId = Math.max(state.lastLogId, entry.id);
    const row = document.createElement("div");
    row.className = "log-line";

    const ts = document.createElement("span");
    ts.className = "log-ts";
    ts.textContent = `[${entry.timestamp}]`;

    const lvl = document.createElement("span");
    lvl.className = `log-lvl log-lvl-${entry.level}`;
    lvl.textContent = entry.level;

    const msg = document.createElement("span");
    msg.textContent = entry.message;

    row.append(ts, lvl, msg);
    box.appendChild(row);
  }
  box.scrollTop = box.scrollHeight;
}

async function pollLogsOnce() {
  try {
    const data = await apiJson(`/api/logs?since=${state.lastLogId}`);
    appendLogEntries(data.entries);
    updatePipelineBanner(data.pipeline);
    if (!data.pipeline.running && state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
      await loadDashboard();
    }
  } catch {
    // Mantém polling silencioso até servidor responder
  }
}

function startLogPolling() {
  if (state.pollTimer) return;
  state.pollTimer = setInterval(pollLogsOnce, 700);
}

function ensurePipelinePolling(pipeline) {
  if (!pipeline.running || state.pollTimer) return;
  // Lambda does not expose its process-local log buffer. Poll its persisted
  // status less often while the worker holds the state lock.
  const intervalMs = pipeline.poll_logs === false ? 5000 : 700;
  state.pollTimer = setInterval(pollLogsOnce, intervalMs);
}

document.getElementById("btn-run-sim").addEventListener("click", async () => {
  const btn = document.getElementById("btn-run-sim");
  btn.disabled = true;
  btn.textContent = "Simulando...";
  try {
    const res = await apiJson("/api/pipeline/run", {
      method: "POST",
      body: JSON.stringify({ mode: "simulation" }),
    });
    renderSimulationPreview(res);
    if (res.pipeline) updatePipelineBanner(res.pipeline);
    await pollLogsOnce();
    showToast("Simulação concluída sem alterações em disco ou SQLite.", "ok");
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "Executar Simulação";
  }
});

document.getElementById("btn-run-real").addEventListener("click", async () => {
  try {
    const res = await apiJson("/api/pipeline/run", {
      method: "POST",
      body: JSON.stringify({ mode: "real" }),
    });
    const pipeline = res.pipeline || {};
    updatePipelineBanner(pipeline);
    if (pipeline.status === "running" && pipeline.poll_logs !== false) startLogPolling();
    if (pipeline.status === "busy") {
      showToast(pipeline.last_message || "Já existe uma execução em andamento na AWS.", "err");
      return;
    }
    const message = pipeline.status === "queued"
      ? (pipeline.last_message || "Modo Real enfileirado na AWS. O Telegram receberá o rascunho quando a execução terminar.")
      : "Modo Real iniciado: gerando post e enviando ao Telegram.";
    showToast(message, "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
});

document.getElementById("btn-close-sim-preview").addEventListener("click", () => {
  document.getElementById("sim-preview-card").classList.add("hidden");
});

document.getElementById("btn-refresh-dashboard").addEventListener("click", async () => {
  await loadDashboard();
  await pollLogsOnce();
});

document.getElementById("btn-clear-logs").addEventListener("click", async () => {
  await apiJson("/api/logs/clear", { method: "POST" });
  document.getElementById("log-console").innerHTML = '<div class="log-empty">Logs limpos.</div>';
});

document.querySelectorAll("[data-history-view]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const view = btn.dataset.historyView;
    document.querySelectorAll("[data-history-view]").forEach((b) => {
      b.classList.toggle("active", b.dataset.historyView === view);
    });
    document.getElementById("history-posts-wrap").classList.toggle("hidden", view !== "posts");
    document.getElementById("history-articles-wrap").classList.toggle("hidden", view !== "articles");
  });
});

async function openOutputModal(filename) {
  try {
    const data = await apiJson(`/api/output/${encodeURIComponent(filename)}`);
    document.getElementById("modal-title").textContent = data.filename;
    document.getElementById("modal-body").textContent = data.content;
    document.getElementById("post-modal").classList.remove("hidden");
  } catch (err) {
    showToast(`Arquivo não disponível em output/: ${err.message}`, "err");
  }
}

document.getElementById("btn-close-modal").addEventListener("click", () => {
  document.getElementById("post-modal").classList.add("hidden");
});
document.getElementById("modal-backdrop").addEventListener("click", () => {
  document.getElementById("post-modal").classList.add("hidden");
});

/* ==================== ABA 2: CHAVES (.env) E TESTES ==================== */
function renderEnvForm(data) {
  state.envFields = data.fields || [];
  state.clearSecrets.clear();

  const envBadge = document.getElementById("env-file-badge");
  envBadge.className = data.env_exists ? "badge badge-ok" : "badge badge-warn";
  envBadge.textContent = data.env_exists ? ".env ativo" : ".env será criado ao salvar";

  const container = document.getElementById("env-fields-container");
  const socialContainer = document.getElementById("social-env-fields-container");
  container.innerHTML = "";
  socialContainer.innerHTML = "";
  const socialKeys = new Set([
    "LINKEDIN_ACCESS_TOKEN", "BLUESKY_HANDLE", "BLUESKY_APP_PASSWORD", "DEVTO_API_KEY",
    "X_CLIENT_ID", "X_CLIENT_SECRET", "X_REDIRECT_URI",
  ]);

  for (const field of state.envFields) {
    const targetContainer = socialKeys.has(field.key) ? socialContainer : container;
    const wrap = document.createElement("div");
    wrap.className = "env-field";

    const label = document.createElement("label");
    label.setAttribute("for", `env-${field.key}`);
    label.textContent = field.label + (field.required ? " *" : "");
    wrap.appendChild(label);

    const row = document.createElement("div");
    row.className = "input-with-action";

    if (field.type === "select") {
      const sel = document.createElement("select");
      sel.id = `env-${field.key}`;
      const options = new Set(field.options || []);
      if (field.value) options.add(field.value);
      for (const optVal of options) {
        const opt = document.createElement("option");
        opt.value = optVal;
        opt.textContent = optVal;
        if (optVal === field.value) opt.selected = true;
        sel.appendChild(opt);
      }
      row.appendChild(sel);
    } else {
      const input = document.createElement("input");
      input.id = `env-${field.key}`;
      input.type = field.type === "secret" ? "password" : "text";
      input.autocomplete = "off";
      if (field.type === "secret") {
        input.value = "";
        input.placeholder = field.configured
          ? `Salva (${field.masked_value}) — deixe vazio para manter`
          : (field.placeholder || "");
      } else {
        input.value = field.value || "";
        input.placeholder = field.placeholder || "";
      }
      row.appendChild(input);

      if (field.type === "secret" && field.configured) {
        const clearBtn = document.createElement("button");
        clearBtn.type = "button";
        clearBtn.className = "btn btn-xs btn-ghost";
        clearBtn.textContent = "Limpar";
        clearBtn.addEventListener("click", () => {
          if (state.clearSecrets.has(field.key)) {
            state.clearSecrets.delete(field.key);
            clearBtn.textContent = "Limpar";
            input.placeholder = `Salva (${field.masked_value}) — deixe vazio para manter`;
          } else {
            state.clearSecrets.add(field.key);
            input.value = "";
            input.placeholder = "Será removida ao salvar";
            clearBtn.textContent = "Desfazer";
          }
        });
        row.appendChild(clearBtn);
      }

      if (field.key === "TELEGRAM_CHAT_ID") {
        const discoverBtn = document.createElement("button");
        discoverBtn.type = "button";
        discoverBtn.id = "btn-discover-chat";
        discoverBtn.className = "btn btn-sm btn-secondary";
        discoverBtn.textContent = "Descobrir Chat ID";
        discoverBtn.addEventListener("click", discoverTelegramChat);
        row.appendChild(discoverBtn);
      }
    }

    wrap.appendChild(row);

    const help = document.createElement("div");
    help.className = "field-help";
    help.textContent = field.description + (field.type === "secret" && field.configured ? ` | Atual: ${field.masked_value}` : "");
    wrap.appendChild(help);

    targetContainer.appendChild(wrap);
  }
}

async function loadEnv() {
  try {
    const data = await apiJson("/api/env");
    renderEnvForm(data);
  } catch (err) {
    showToast(`Erro ao carregar .env: ${err.message}`, "err");
  }
}

async function saveEnvForm(e, socialOnly) {
  e.preventDefault();
  const btn = e.submitter;
  btn.disabled = true;
  try {
    const values = {};
    const keys = [];
    for (const field of state.envFields) {
      const el = document.getElementById(`env-${field.key}`);
      if (!el) continue;
      const isSocial = el.closest("#social-env-fields-container") !== null;
      if (isSocial !== socialOnly) continue;
      values[field.key] = el.value;
      keys.push(field.key);
    }
    const updated = await apiJson("/api/env", {
      method: "POST",
      body: JSON.stringify({
        values,
        clear_keys: Array.from(state.clearSecrets).filter((key) => keys.includes(key)),
      }),
    });
    renderEnvForm(updated);
    await loadDashboard();
    showToast(socialOnly ? "Credenciais sociais salvas com segurança no .env." : "Chaves salvas com segurança no .env.", "ok");
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    btn.disabled = false;
  }
}

document.getElementById("form-env").addEventListener("submit", (e) => saveEnvForm(e, false));
document.getElementById("form-social-env").addEventListener("submit", (e) => saveEnvForm(e, true));

const SOCIAL_LABELS = { linkedin: "LinkedIn", bluesky: "Bluesky", devto: "Dev.to", x: "X" };

function setIntegrationPauseState(network, paused) {
  const status = document.getElementById(`integration-status-${network}`);
  if (!status) return;
  const known = typeof paused === "boolean";
  status.textContent = known ? (paused ? "Pausado" : "Ativo") : "Estado desconhecido";
  status.classList.toggle("is-paused", known && paused);
  status.classList.toggle("is-active", known && !paused);
  status.classList.toggle("is-unknown", !known);
}

async function loadSocialNetworkControls() {
  try {
    const states = await apiJson("/api/social-networks");
    for (const network of ["linkedin", "bluesky", "x"]) {
      setIntegrationPauseState(network, states?.[network]?.paused);
    }
    const container = document.getElementById("social-network-controls");
    container.innerHTML = "";
    for (const [network, label] of Object.entries(SOCIAL_LABELS)) {
      const card = document.createElement("label");
      card.className = "test-box";
      const toggle = document.createElement("input");
      toggle.type = "checkbox";
      toggle.checked = Boolean(states[network]?.paused);
      const title = document.createElement("strong");
      title.textContent = `${label} — Pausado`;
      const detail = document.createElement("span");
      detail.className = "field-help";
      detail.textContent = toggle.checked ? "Publicações bloqueadas" : "Publicação habilitada";
      toggle.addEventListener("change", async () => {
        toggle.disabled = true;
        try {
          const res = await apiJson(`/api/social-networks/${network}/pause`, {
            method: "POST",
            body: JSON.stringify({ paused: toggle.checked }),
          });
          toggle.checked = res.paused;
          detail.textContent = res.paused ? "Publicações bloqueadas" : "Publicação habilitada";
          setIntegrationPauseState(network, res.paused);
          showToast(`${label}: ${res.paused ? "pausado" : "retomado"}.`, "ok");
        } catch (err) {
          toggle.checked = !toggle.checked;
          showToast(err.message, "err");
        } finally {
          toggle.disabled = false;
        }
      });
      card.append(toggle, title, detail);
      container.appendChild(card);
    }
  } catch (err) {
    showToast(`Erro ao carregar estados das redes: ${err.message}`, "err");
  }
}

async function discoverTelegramChat() {
  const btn = document.getElementById("btn-discover-chat");
  const box = document.getElementById("telegram-discover-box");
  const tokenVal = (document.getElementById("env-TELEGRAM_BOT_TOKEN")?.value || "").trim();
  btn.disabled = true;
  btn.textContent = "Buscando...";
  try {
    const res = await apiJson("/api/telegram/discover-chat", {
      method: "POST",
      body: JSON.stringify({ bot_token: tokenVal || null }),
    });
    box.classList.remove("hidden");
    box.innerHTML = "";

    const msgEl = document.createElement("div");
    msgEl.textContent = `${res.message}${res.latency_ms ? ` (${res.latency_ms} ms)` : ""}`;
    box.appendChild(msgEl);

    if (res.chats && res.chats.length > 0) {
      const pills = document.createElement("div");
      pills.className = "chat-pills";
      for (const ch of res.chats) {
        const pill = document.createElement("button");
        pill.type = "button";
        pill.className = "btn btn-xs btn-secondary";
        pill.textContent = `${ch.label} (${ch.type}: ${ch.id})`;
        pill.addEventListener("click", () => {
          document.getElementById("env-TELEGRAM_CHAT_ID").value = ch.id;
          showToast(`Chat ID ${ch.id} selecionado. Clique em Salvar no .env.`, "ok");
        });
        pills.appendChild(pill);
      }
      box.appendChild(pills);
      if (res.chats.length === 1) {
        document.getElementById("env-TELEGRAM_CHAT_ID").value = res.chats[0].id;
        showToast(`Chat ID ${res.chats[0].id} preenchido automaticamente!`, "ok");
      }
    }
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "Descobrir Chat ID";
  }
}

function integrationTestIndicatorStatus(result) {
  if (!result || typeof result.ok !== "boolean") {
    return { label: "Não verificado", className: "is-unknown" };
  }
  return result.ok
    ? { label: "Teste aprovado", className: "is-success" }
    : { label: "Falha no teste", className: "is-error" };
}

function updateIntegrationTestIndicator(service, result, indicatorId = `integration-status-${service}`) {
  const indicator = document.getElementById(indicatorId);
  if (!indicator) return;
  const status = integrationTestIndicatorStatus(result);
  indicator.textContent = status.label;
  indicator.classList.remove("is-unknown", "is-success", "is-error");
  indicator.classList.add(status.className);
}

function updateGeminiTestIndicator(result) {
  updateIntegrationTestIndicator("gemini", result);
}

function updateTelegramTestIndicator(result) {
  updateIntegrationTestIndicator("telegram", result);
}

function updateLinkedInTestIndicator(result) {
  updateIntegrationTestIndicator("linkedin", result, "integration-test-status-linkedin");
}

function updateDevtoTestIndicator(result) {
  updateIntegrationTestIndicator("devto", result);
}

async function runSingleApiTest(service) {
  const endpoints = {
    gemini: "/api/test/gemini",
    telegram: "/api/test/telegram",
    linkedin: "/api/test/linkedin",
    bluesky: "/api/test/bluesky",
    devto: "/api/test/devto",
    x: "/api/test/x",
  };
  const payloads = {
    gemini: () => ({
      api_key: (document.getElementById("env-GEMINI_API_KEY")?.value || "").trim() || null,
      model: (document.getElementById("env-GEMINI_MODEL")?.value || "").trim() || null,
    }),
    telegram: () => ({
      bot_token: (document.getElementById("env-TELEGRAM_BOT_TOKEN")?.value || "").trim() || null,
      chat_id: (document.getElementById("env-TELEGRAM_CHAT_ID")?.value || "").trim() || null,
    }),
    linkedin: () => ({
      access_token: (document.getElementById("env-LINKEDIN_ACCESS_TOKEN")?.value || "").trim() || null,
    }),
    bluesky: () => ({ handle: (document.getElementById("env-BLUESKY_HANDLE")?.value || "").trim() || null, app_password: (document.getElementById("env-BLUESKY_APP_PASSWORD")?.value || "").trim() || null }),
    devto: () => ({ api_key: (document.getElementById("env-DEVTO_API_KEY")?.value || "").trim() || null }),
    x: () => ({}),
  };

  const resultBox = document.getElementById(`result-test-${service}`);
  const testBtn = document.getElementById(`btn-test-${service}`);
  if (testBtn) testBtn.disabled = true;
  if (resultBox) resultBox.textContent = "Testando conexão...";

  try {
    const res = await apiJson(endpoints[service], {
      method: "POST",
      body: JSON.stringify(payloads[service]()),
    });
    const httpTag = res.status_code ? `HTTP ${res.status_code}` : "Sem HTTP";
    const meta = `${httpTag} • ${res.latency_ms} ms`;

    if (resultBox) {
      resultBox.innerHTML = "";
      const badge = document.createElement("span");
      badge.className = `badge ${res.ok ? "badge-ok" : "badge-err"}`;
      badge.textContent = `${res.message} (${meta})`;
      const p = document.createElement("div");
      p.style.marginTop = "6px";
      p.textContent = res.details || "";
      resultBox.append(badge, p);
    }
    if (service === "gemini") updateGeminiTestIndicator(res);
    if (service === "telegram") updateTelegramTestIndicator(res);
    if (service === "linkedin") updateLinkedInTestIndicator(res);
    if (service === "devto") updateDevtoTestIndicator(res);
    await pollLogsOnce();
    return res;
  } catch (err) {
    if (resultBox) resultBox.textContent = `Erro: ${err.message}`;
    if (service === "gemini") updateGeminiTestIndicator(null);
    if (service === "telegram") updateTelegramTestIndicator(null);
    if (service === "linkedin") updateLinkedInTestIndicator(null);
    if (service === "devto") updateDevtoTestIndicator(null);
    return { ok: false };
  } finally {
    if (testBtn) testBtn.disabled = false;
  }
}

document.getElementById("btn-test-gemini").addEventListener("click", () => runSingleApiTest("gemini"));
document.getElementById("btn-test-telegram").addEventListener("click", () => runSingleApiTest("telegram"));
document.getElementById("btn-set-telegram-webhook").addEventListener("click", async () => {
  const button = document.getElementById("btn-set-telegram-webhook");
  const result = document.getElementById("result-telegram-webhook");
  button.disabled = true;
  result.textContent = "Configurando o Telegram para enviar updates ao endpoint HTTPS...";
  try {
    const response = await apiJson("/api/telegram/webhook/configure", { method: "POST", body: "{}" });
    result.textContent = response.message || "Webhook configurado.";
    showToast("Webhook do Telegram configurado.", "ok");
  } catch (err) {
    result.textContent = `Erro: ${err.message}`;
    showToast(err.message, "err");
  } finally {
    button.disabled = false;
  }
});
document.getElementById("btn-test-linkedin").addEventListener("click", () => runSingleApiTest("linkedin"));
document.getElementById("btn-test-bluesky").addEventListener("click", () => runSingleApiTest("bluesky"));
document.getElementById("btn-test-devto").addEventListener("click", () => runSingleApiTest("devto"));
document.getElementById("btn-test-x").addEventListener("click", () => runSingleApiTest("x"));

/* ==================== ABA 3: FONTES RSS, DESCOBERTA IA E FILTROS ==================== */
document.getElementById("btn-discover-feeds").addEventListener("click", async () => {
  const input = document.getElementById("discover-theme");
  const btn = document.getElementById("btn-discover-feeds");
  const box = document.getElementById("discover-results");
  const theme = input.value.trim();

  if (theme.length < 2) {
    showToast("Digite um tema ou nicho para pesquisar feeds.", "err");
    return;
  }

  btn.disabled = true;
  btn.textContent = "Pesquisando e validando URLs...";
  box.classList.remove("hidden");
  box.innerHTML = '<div class="muted">Consultando Gemini e validando resposta XML/RSS real de cada link...</div>';

  try {
    const res = await apiJson("/api/feeds/discover", {
      method: "POST",
      body: JSON.stringify({ theme }),
    });
    box.innerHTML = "";

    const msg = document.createElement("div");
    msg.className = "muted";
    msg.textContent = res.message || "";
    box.appendChild(msg);

    const suggestions = res.suggestions || [];
    if (suggestions.length > 0) {
      const checkboxes = [];
      for (const item of suggestions) {
        const row = document.createElement("label");
        row.className = "discover-item";

        const chk = document.createElement("input");
        chk.type = "checkbox";
        chk.checked = true;
        checkboxes.push({ chk, item });

        const info = document.createElement("div");
        info.className = "feed-info";
        const strong = document.createElement("strong");
        strong.textContent = `${item.name} (${item.category} • ${item.items_count} itens)`;
        const urlEl = document.createElement("div");
        urlEl.className = "feed-url";
        urlEl.textContent = item.url;
        const sample = document.createElement("div");
        sample.className = "field-help";
        sample.textContent = item.sample_title ? `Último título: ${item.sample_title}` : "";
        info.append(strong, urlEl, sample);

        row.append(chk, info);
        box.appendChild(row);
      }

      const actions = document.createElement("div");
      actions.className = "actions-row";
      const addBtn = document.createElement("button");
      addBtn.type = "button";
      addBtn.className = "btn btn-primary btn-sm";
      addBtn.textContent = "Adicionar selecionados ao feeds.yaml";
      addBtn.addEventListener("click", async () => {
        const existingLower = new Set(state.feeds.map((f) => f.url.trim().toLowerCase()));
        const toAdd = checkboxes
          .filter((x) => x.chk.checked && !existingLower.has(x.item.url.trim().toLowerCase()))
          .map((x) => ({
            name: x.item.name,
            url: x.item.url,
            category: x.item.category || "geral",
            enabled: true,
          }));
        if (!toAdd.length) {
          showToast("Nenhum feed novo selecionado.", "err");
          return;
        }
        await persistFeeds([...state.feeds, ...toAdd]);
        box.classList.add("hidden");
      });
      actions.appendChild(addBtn);
      box.appendChild(actions);
    }
    await pollLogsOnce();
  } catch (err) {
    box.innerHTML = "";
    const errDiv = document.createElement("div");
    errDiv.className = "muted";
    errDiv.textContent = `Erro: ${err.message}`;
    box.appendChild(errDiv);
    showToast(err.message, "err");
  } finally {
    btn.disabled = false;
    btn.textContent = "Pesquisar novas fontes com IA";
  }
});

function renderFeeds() {
  const wrap = document.getElementById("feeds-list");
  if (!state.feeds.length) {
    wrap.innerHTML = '<div class="muted">Nenhum feed configurado.</div>';
    return;
  }
  wrap.innerHTML = "";
  state.feeds.forEach((feed, idx) => {
    const item = document.createElement("div");
    item.className = "feed-item";

    const info = document.createElement("div");
    info.className = "feed-info";
    const title = document.createElement("strong");
    title.textContent = `${feed.name} [${feed.category}]`;
    const url = document.createElement("div");
    url.className = "feed-url";
    url.textContent = feed.url;
    info.append(title, url);

    const controls = document.createElement("div");
    controls.className = "actions-row";

    const toggleBtn = document.createElement("button");
    toggleBtn.type = "button";
    toggleBtn.className = `badge ${feed.enabled ? "badge-ok" : "badge-neutral"}`;
    toggleBtn.style.border = "none";
    toggleBtn.style.cursor = "pointer";
    toggleBtn.textContent = feed.enabled ? "Ativo" : "Pausado";
    toggleBtn.addEventListener("click", async () => {
      const updated = state.feeds.map((f, i) => (i === idx ? { ...f, enabled: !f.enabled } : f));
      await persistFeeds(updated);
    });

    const editBtn = document.createElement("button");
    editBtn.type = "button";
    editBtn.className = "btn btn-xs btn-ghost";
    editBtn.textContent = "Editar";
    editBtn.addEventListener("click", () => {
      document.getElementById("feed-edit-index").value = String(idx);
      document.getElementById("feed-name").value = feed.name;
      document.getElementById("feed-url").value = feed.url;
      document.getElementById("feed-category").value = feed.category;
      document.getElementById("feed-enabled").checked = Boolean(feed.enabled);
      document.getElementById("btn-submit-feed").textContent = "Atualizar feed";
      document.getElementById("btn-cancel-feed-edit").classList.remove("hidden");
    });

    const delBtn = document.createElement("button");
    delBtn.type = "button";
    delBtn.className = "btn btn-xs btn-danger";
    delBtn.textContent = "Remover";
    delBtn.addEventListener("click", async () => {
      const updated = state.feeds.filter((_, i) => i !== idx);
      await persistFeeds(updated);
    });

    controls.append(toggleBtn, editBtn, delBtn);
    item.append(info, controls);
    wrap.appendChild(item);
  });
}

async function persistFeeds(feedsList) {
  try {
    const res = await apiJson("/api/feeds", {
      method: "PUT",
      body: JSON.stringify({ feeds: feedsList }),
    });
    state.feeds = res.feeds || [];
    renderFeeds();
    showToast("Feeds salvos em config/feeds.yaml.", "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
}

function resetFeedForm() {
  document.getElementById("feed-edit-index").value = "-1";
  document.getElementById("feed-name").value = "";
  document.getElementById("feed-url").value = "";
  document.getElementById("feed-category").value = "seginfo";
  document.getElementById("feed-enabled").checked = true;
  document.getElementById("btn-submit-feed").textContent = "Adicionar feed";
  document.getElementById("btn-cancel-feed-edit").classList.add("hidden");
}

document.getElementById("btn-cancel-feed-edit").addEventListener("click", resetFeedForm);

document.getElementById("form-add-feed").addEventListener("submit", async (e) => {
  e.preventDefault();
  const idx = Number(document.getElementById("feed-edit-index").value);
  const entry = {
    name: document.getElementById("feed-name").value.trim(),
    url: document.getElementById("feed-url").value.trim(),
    category: document.getElementById("feed-category").value.trim() || "geral",
    enabled: document.getElementById("feed-enabled").checked,
  };
  if (!entry.name || !entry.url) {
    showToast("Preencha nome e URL do feed.", "err");
    return;
  }
  const updated = idx >= 0
    ? state.feeds.map((f, i) => (i === idx ? entry : f))
    : [...state.feeds, entry];
  await persistFeeds(updated);
  resetFeedForm();
});

async function loadFeeds() {
  try {
    const data = await apiJson("/api/feeds");
    state.feeds = data.feeds || [];
    renderFeeds();
  } catch (err) {
    showToast(`Erro ao carregar feeds: ${err.message}`, "err");
  }
}

function renderFilterChips(kind) {
  const list = state[kind];
  const container = document.getElementById(`chips-${kind}`);
  document.getElementById(`count-${kind}`).textContent = String(list.length);
  container.innerHTML = "";

  if (!list.length) {
    const empty = document.createElement("span");
    empty.className = "muted";
    empty.textContent = "Nenhum termo cadastrado.";
    container.appendChild(empty);
    return;
  }

  list.forEach((term, idx) => {
    const chip = document.createElement("span");
    chip.className = "chip";
    const txt = document.createElement("span");
    txt.textContent = term;
    const del = document.createElement("button");
    del.type = "button";
    del.title = "Remover termo";
    del.textContent = "×";
    del.addEventListener("click", () => {
      state[kind].splice(idx, 1);
      renderFilterChips(kind);
      scheduleSimulation();
    });
    chip.append(txt, del);
    container.appendChild(chip);
  });
}

function addTermsFromInput(kind) {
  const input = document.getElementById(`input-${kind}`);
  const raw = input.value.trim();
  if (!raw) return;
  const parts = raw.split(",").map((p) => p.trim()).filter(Boolean);
  const existingLower = new Set(state[kind].map((t) => t.toLowerCase()));
  for (const part of parts) {
    if (!existingLower.has(part.toLowerCase())) {
      state[kind].push(part);
      existingLower.add(part.toLowerCase());
    }
  }
  input.value = "";
  renderFilterChips(kind);
  scheduleSimulation();
}

document.getElementById("btn-add-whitelist").addEventListener("click", () => addTermsFromInput("whitelist"));
document.getElementById("btn-add-blacklist").addEventListener("click", () => addTermsFromInput("blacklist"));
["whitelist", "blacklist"].forEach((kind) => {
  document.getElementById(`input-${kind}`).addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      addTermsFromInput(kind);
    }
  });
});

document.getElementById("btn-save-filters").addEventListener("click", async () => {
  try {
    const res = await apiJson("/api/filters", {
      method: "PUT",
      body: JSON.stringify({ whitelist: state.whitelist, blacklist: state.blacklist }),
    });
    state.whitelist = res.whitelist || [];
    state.blacklist = res.blacklist || [];
    renderFilterChips("whitelist");
    renderFilterChips("blacklist");
    showToast("Filtros salvos em config/filters.yaml.", "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
});

document.getElementById("btn-reset-filters").addEventListener("click", async () => {
  const button = document.getElementById("btn-reset-filters");
  const confirmed = await confirmDestructiveAction({
    title: "Restaurar filtros padrão?",
    description: "Os termos atuais da whitelist e da blacklist serão substituídos pelos valores padrão.",
    confirmLabel: "Restaurar filtros",
    trigger: button,
  });
  if (!confirmed) return;

  await runButtonAction(button, "Restaurando filtros...", async () => {
    try {
      const res = await apiJson("/api/filters/reset", { method: "POST" });
      state.whitelist = res.whitelist || [];
      state.blacklist = res.blacklist || [];
      renderFilterChips("whitelist");
      renderFilterChips("blacklist");
      scheduleSimulation();
      showToast("Filtros restaurados para o padrão.", "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  }, [document.getElementById("btn-save-filters")]);
});

async function loadFilters() {
  try {
    const data = await apiJson("/api/filters");
    state.whitelist = data.whitelist || [];
    state.blacklist = data.blacklist || [];
    renderFilterChips("whitelist");
    renderFilterChips("blacklist");
  } catch (err) {
    showToast(`Erro ao carregar filtros: ${err.message}`, "err");
  }
}

async function runSimulation() {
  const titulo = document.getElementById("sim-title").value;
  const texto = document.getElementById("sim-body").value;
  const box = document.getElementById("sim-result");

  if (!titulo.trim() && !texto.trim()) {
    box.className = "sim-result sim-neutral";
    box.textContent = "Digite um título ou resumo acima para simular o filtro em tempo real.";
    return;
  }

  try {
    const res = await apiJson("/api/filters/simulate", {
      method: "POST",
      body: JSON.stringify({
        titulo,
        texto,
        whitelist: state.whitelist,
        blacklist: state.blacklist,
      }),
    });
    box.className = `sim-result ${res.approved ? "sim-approved" : "sim-rejected"}`;
    box.innerHTML = "";

    const strong = document.createElement("strong");
    strong.textContent = res.approved ? "APROVADO PARA CURADORIA — " : "DESCARTADO PELO FILTRO — ";
    const reason = document.createElement("span");
    reason.textContent = res.reason;
    box.append(strong, reason);

    if (res.matched_whitelist?.length || res.matched_blacklist?.length) {
      const details = document.createElement("div");
      details.className = "field-help";
      details.style.marginTop = "6px";
      const parts = [];
      if (res.matched_whitelist?.length) parts.push(`Whitelist: ${res.matched_whitelist.join(", ")}`);
      if (res.matched_blacklist?.length) parts.push(`Blacklist: ${res.matched_blacklist.join(", ")}`);
      details.textContent = parts.join(" | ");
      box.appendChild(details);
    }
  } catch (err) {
    box.className = "sim-result sim-rejected";
    box.textContent = `Erro na simulação: ${err.message}`;
  }
}

function scheduleSimulation() {
  clearTimeout(state.simTimer);
  state.simTimer = setTimeout(runSimulation, 180);
}

document.getElementById("sim-title").addEventListener("input", scheduleSimulation);
document.getElementById("sim-body").addEventListener("input", scheduleSimulation);

/* ==================== ABA 4: DECIDIR DEPOIS ==================== */
function renderDeferred() {
  const wrap = document.getElementById("deferred-list");
  const defBadge = document.getElementById("badge-deferred-count");
  defBadge.textContent = String(state.deferredItems.length);
  defBadge.classList.toggle("hidden", state.deferredItems.length === 0);

  if (!state.deferredItems.length) {
    wrap.innerHTML = '<div class="muted">Nenhum rascunho pendente em Decidir Depois.</div>';
    return;
  }

  wrap.innerHTML = "";
  for (const item of state.deferredItems) {
    const card = document.createElement("div");
    card.className = "deferred-card";

    const meta = document.createElement("div");
    meta.className = "deferred-meta";
    const leftMeta = document.createElement("div");
    leftMeta.className = "mono-meta";
    leftMeta.textContent = `#${item.id} • ${item.filename || "sem arquivo"} • ${item.created_at}`;

    const preBadge = document.createElement("span");
    preBadge.className = `badge ${item.preflight_ok ? "badge-ok" : "badge-err"}`;
    preBadge.textContent = item.preflight_ok ? "Preflight Liberado" : "Preflight Bloqueado";
    meta.append(leftMeta, preBadge);

    const titleField = document.createElement("div");
    titleField.className = "field";
    const titleInput = document.createElement("input");
    titleInput.type = "text";
    titleInput.value = item.titulo || "";
    titleInput.maxLength = 160;
    titleField.appendChild(titleInput);

    const textArea = document.createElement("textarea");
    textArea.className = "deferred-editor";
    textArea.rows = 8;
    textArea.value = item.post_text || "";

    const charInfo = document.createElement("div");
    charInfo.className = "field-help";
    const refreshCounter = () => {
      const len = textArea.value.trim().length;
      const blockers = item.preflight_bloqueios?.length ? ` | Bloqueios: ${item.preflight_bloqueios.join(", ")}` : "";
      charInfo.textContent = `${len} / 3.000 caracteres${blockers}`;
    };
    refreshCounter();
    textArea.addEventListener("input", refreshCounter);

    const actions = document.createElement("div");
    actions.className = "actions-row";

    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.className = "btn btn-secondary btn-sm";
    saveBtn.textContent = "Salvar edição";

    const pubBtn = document.createElement("button");
    pubBtn.type = "button";
    pubBtn.className = "btn btn-primary btn-sm";
    pubBtn.textContent = "Aprovar e Publicar no LinkedIn";

    const rejBtn = document.createElement("button");
    rejBtn.type = "button";
    rejBtn.className = "btn btn-danger btn-sm";
    rejBtn.textContent = "Reprovar e Excluir";

    const setBusy = (busy) => {
      saveBtn.disabled = busy;
      pubBtn.disabled = busy;
      rejBtn.disabled = busy;
    };

    saveBtn.addEventListener("click", async () => {
      setBusy(true);
      try {
        await apiJson(`/api/deferred/${item.id}`, {
          method: "PUT",
          body: JSON.stringify({ titulo: titleInput.value, content: textArea.value }),
        });
        await loadDeferred();
        await loadDashboard();
        showToast(`Rascunho #${item.id} salvo.`, "ok");
      } catch (err) {
        showToast(err.message, "err");
      } finally {
        setBusy(false);
      }
    });

    pubBtn.addEventListener("click", async () => {
      setBusy(true);
      try {
        const res = await apiJson(`/api/deferred/${item.id}/publish`, {
          method: "POST",
          body: JSON.stringify({ titulo: titleInput.value, content: textArea.value }),
        });
        await loadDeferred();
        await loadDashboard();
        await pollLogsOnce();
        showToast(`Publicado no LinkedIn (ID: ${res.linkedin_post_id})!`, "ok");
      } catch (err) {
        showToast(err.message, "err");
      } finally {
        setBusy(false);
      }
    });

    rejBtn.addEventListener("click", async () => {
      const confirmed = await confirmDestructiveAction({
        title: "Reprovar e excluir rascunho?",
        description: `O rascunho #${item.id} será reprovado e removido de output/. Esta ação não pode ser desfeita.`,
        confirmLabel: "Reprovar e excluir",
        trigger: rejBtn,
      });
      if (!confirmed) return;

      await runButtonAction(rejBtn, "Excluindo rascunho...", async () => {
        try {
          await apiJson(`/api/deferred/${item.id}/reject`, {
            method: "POST",
            body: JSON.stringify({}),
          });
          await loadDeferred();
          await loadDashboard();
          await pollLogsOnce();
          showToast(`Rascunho #${item.id} excluído.`, "ok");
        } catch (err) {
          showToast(err.message, "err");
        }
      }, [saveBtn, pubBtn], wrap);
    });

    actions.append(saveBtn, pubBtn, rejBtn);
    card.append(meta, titleField, textArea, charInfo, actions);
    wrap.appendChild(card);
  }
}

async function loadDeferred() {
  try {
    const data = await apiJson("/api/deferred");
    state.deferredItems = data.items || [];
    renderDeferred();
  } catch (err) {
    showToast(`Erro ao carregar Decidir Depois: ${err.message}`, "err");
  }
}

document.getElementById("btn-sync-deferred").addEventListener("click", async () => {
  const btn = document.getElementById("btn-sync-deferred");
  btn.disabled = true;
  try {
    const res = await apiJson("/api/deferred/sync", {
      method: "POST",
      body: JSON.stringify({}),
    });
    state.deferredItems = res.items || [];
    renderDeferred();
    await loadDashboard();
    await pollLogsOnce();
    const s = res.summary || {};
    showToast(
      `Sincronizado: ${s.promoted_deferred || 0} promovido(s), ${s.imported_orphans || 0} órfão(s).`,
      "ok",
    );
  } catch (err) {
    showToast(err.message, "err");
  } finally {
    btn.disabled = false;
  }
});

/* ==================== ABA 5: TOM EDITORIAL ==================== */
function updateEditorialMetrics() {
  const text = document.getElementById("editorial-textarea").value;
  const lines = text ? text.split("\n").length : 0;
  document.getElementById("editorial-metrics").textContent = `${text.length} caracteres • ${lines} linhas`;
}

async function loadEditorial() {
  try {
    const data = await apiJson("/api/editorial");
    document.getElementById("editorial-textarea").value = data.content || "";
    updateEditorialMetrics();
  } catch (err) {
    showToast(`Erro ao carregar guia editorial: ${err.message}`, "err");
  }
}

document.getElementById("editorial-textarea").addEventListener("input", updateEditorialMetrics);

document.getElementById("btn-save-editorial").addEventListener("click", async () => {
  const content = document.getElementById("editorial-textarea").value;
  try {
    const res = await apiJson("/api/editorial", {
      method: "PUT",
      body: JSON.stringify({ content }),
    });
    document.getElementById("editorial-textarea").value = res.content;
    updateEditorialMetrics();
    showToast("Tom editorial salvo em config/editorial_voz.md.", "ok");
  } catch (err) {
    showToast(err.message, "err");
  }
});

document.getElementById("btn-reset-editorial").addEventListener("click", async () => {
  const button = document.getElementById("btn-reset-editorial");
  const confirmed = await confirmDestructiveAction({
    title: "Restaurar tom editorial padrão?",
    description: "O texto editorial atual será substituído pelo guia padrão.",
    confirmLabel: "Restaurar tom editorial",
    trigger: button,
  });
  if (!confirmed) return;

  await runButtonAction(button, "Restaurando tom...", async () => {
    try {
      const res = await apiJson("/api/editorial/reset", { method: "POST" });
      document.getElementById("editorial-textarea").value = res.content;
      updateEditorialMetrics();
      showToast("Tom editorial restaurado para o padrão.", "ok");
    } catch (err) {
      showToast(err.message, "err");
    }
  }, [document.getElementById("btn-save-editorial")]);
});

/* ==================== INICIALIZAÇÃO ==================== */
window.addEventListener("DOMContentLoaded", async () => {
  document.getElementById("btn-connect-x").addEventListener("click", () => {
    window.location.assign("/api/x/oauth/start");
  });
  const oauthResult = new URLSearchParams(window.location.search).get("x_oauth");
  if (oauthResult) {
    const messages = { connected: "Conta X conectada com OAuth 2.0.", denied: "A autorização do X foi cancelada.", error: "Não foi possível conectar o X. Confira a configuração e tente novamente." };
    showToast(messages[oauthResult] || messages.error, oauthResult === "connected" ? "ok" : "err");
    window.history.replaceState({}, document.title, window.location.pathname);
  }
  // AWS serializa operações que compartilham o estado SQLite no S3.
  // Carregar os recursos iniciais em paralelo retornava 503 por contenção do lock.
  for (const load of [
    loadDashboard,
    loadEnv,
    loadSocialNetworkControls,
    loadFeeds,
    loadFilters,
    loadDeferred,
    loadEditorial,
    pollLogsOnce,
  ]) {
    await load();
  }
});
