"use strict";

/**
 * Module 15 — Enterprise Administration Console
 * Vanilla JS client for Core Engine REST APIs (/api/v1/...)
 */

const API_PREFIX = "/api/v1";
const STORAGE_KEYS = {
  TOKEN: "m15_jwt_token",
  USER: "m15_user",
  THEME: "m15_theme",
};

const DEMO_CREDENTIALS = {
  Admin: { username: "admin", password: "admin123", role: "Admin" },
  Reviewer: { username: "reviewer", password: "reviewer123", role: "Reviewer" },
  AppOwner: { username: "appowner", password: "appowner123", role: "AppOwner" },
};

const state = {
  activeView: "overview",
  token: localStorage.getItem(STORAGE_KEYS.TOKEN) || "",
  user: safeJsonParse(localStorage.getItem(STORAGE_KEYS.USER), null),
  tmEntries: [],
  glossaryRules: [],
  languages: [],
  auditEvents: [],
  logs: [],
  agents: [],
  selectedApprovals: new Set(),
  autoRefreshTimer: null,
};

function safeJsonParse(raw, fallback) {
  if (!raw) return fallback;
  try {
    return JSON.parse(raw);
  } catch {
    return fallback;
  }
}

function escapeHtml(value) {
  return String(value ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function showToast(message, type = "info") {
  const container = document.getElementById("toastContainer");
  if (!container) return;
  const toast = document.createElement("div");
  toast.className = `toast toast-${type}`;
  toast.textContent = message;
  container.appendChild(toast);
  setTimeout(() => {
    toast.remove();
  }, 4000);
}

/* -------------------------------------------------------------------------- */
/* HTTP Client                                                                */
/* -------------------------------------------------------------------------- */

async function apiFetch(path, options = {}) {
  const url = path.startsWith("http") ? path : `${API_PREFIX}${path}`;
  const headers = new Headers(options.headers || {});

  if (state.token) {
    headers.set("Authorization", `Bearer ${state.token}`);
  }
  if (options.body && !(options.body instanceof FormData) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const response = await fetch(url, {
    ...options,
    headers,
  });

  const contentType = response.headers.get("content-type") || "";
  const isJson = contentType.includes("application/json");
  const payload = isJson ? await response.json().catch(() => ({})) : await response.text();

  if (!response.ok) {
    const errMsg =
      (isJson && (payload.error || payload.message || payload.detail)) ||
      (typeof payload === "string" && payload) ||
      `HTTP ${response.status}`;
    const error = new Error(errMsg);
    error.status = response.status;
    throw error;
  }

  return payload;
}

/* -------------------------------------------------------------------------- */
/* Theme & Navigation                                                         */
/* -------------------------------------------------------------------------- */

function initTheme() {
  const saved = localStorage.getItem(STORAGE_KEYS.THEME) || "dark";
  applyTheme(saved);

  document.getElementById("themeToggleBtn")?.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme") || "dark";
    applyTheme(current === "dark" ? "light" : "dark");
  });
}

function applyTheme(theme) {
  document.documentElement.setAttribute("data-theme", theme);
  localStorage.setItem(STORAGE_KEYS.THEME, theme);
  const icon = document.getElementById("themeIcon");
  if (icon) {
    icon.textContent = theme === "dark" ? "\u2600" : "\u263E";
  }
}

function switchView(viewName) {
  state.activeView = viewName;
  if (window.location.hash !== `#${viewName}`) {
    window.history.replaceState(null, "", `#${viewName}`);
  }

  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.view === viewName);
  });
  document.querySelectorAll(".view-section").forEach((sec) => {
    sec.classList.toggle("active", sec.id === `view-${viewName}`);
  });

  // Close mobile sidebar after selection
  document.getElementById("sidebar")?.classList.remove("open");

  loadViewData(viewName);
}

function initNavigation() {
  document.querySelectorAll(".nav-item").forEach((btn) => {
    btn.addEventListener("click", () => switchView(btn.dataset.view));
  });

  document.getElementById("sidebarToggleBtn")?.addEventListener("click", () => {
    document.getElementById("sidebar")?.classList.toggle("open");
  });

  document.getElementById("refreshAllBtn")?.addEventListener("click", () => {
    loadViewData(state.activeView);
  });

  const initialHash = window.location.hash.replace("#", "");
  const validViews = new Set([
    "overview",
    "languages",
    "tm",
    "approvals",
    "glossary",
    "models",
    "agents",
    "audit",
    "tester",
  ]);
  switchView(validViews.has(initialHash) ? initialHash : "overview");
}

/* -------------------------------------------------------------------------- */
/* Auth & Role Switcher                                                       */
/* -------------------------------------------------------------------------- */

function updateAuthUI() {
  const badge = document.getElementById("sessionBadge");
  const sessionText = document.getElementById("sessionText");
  const logoutBtn = document.getElementById("logoutBtn");
  const roleDisplay = document.getElementById("sidebarRoleDisplay");

  const activeRole = state.user?.role || "";
  document.querySelectorAll(".role-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.role === activeRole);
  });

  if (state.token && state.user) {
    badge?.classList.remove("session-anon");
    badge?.classList.add("session-auth");
    if (sessionText) {
      sessionText.textContent = `${state.user.username} (${state.user.role})`;
    }
    logoutBtn?.classList.remove("hidden");
    if (roleDisplay) {
      roleDisplay.textContent = state.user.role;
      roleDisplay.className = "badge badge-success";
    }
  } else {
    badge?.classList.add("session-anon");
    badge?.classList.remove("session-auth");
    if (sessionText) {
      sessionText.textContent = "Not Signed In";
    }
    logoutBtn?.classList.add("hidden");
    if (roleDisplay) {
      roleDisplay.textContent = "Guest";
      roleDisplay.className = "badge badge-neutral";
    }
  }
}

async function performLogin(credentials) {
  try {
    const data = await apiFetch("/auth/login", {
      method: "POST",
      body: JSON.stringify(credentials),
    });
    const token = data.token || data.access_token || data.jwt || "";
    if (!token) {
      throw new Error("Login response did not include a JWT token");
    }
    const user = {
      username: data.username || data.user?.username || credentials.username,
      role: data.role || data.user?.role || credentials.role || "Admin",
    };

    state.token = token;
    state.user = user;
    localStorage.setItem(STORAGE_KEYS.TOKEN, token);
    localStorage.setItem(STORAGE_KEYS.USER, JSON.stringify(user));

    updateAuthUI();
    showToast(`Signed in as ${user.username} (${user.role})`, "success");
    loadViewData(state.activeView);
  } catch (err) {
    showToast(`Login failed: ${err.message}`, "error");
  }
}

function logout() {
  state.token = "";
  state.user = null;
  localStorage.removeItem(STORAGE_KEYS.TOKEN);
  localStorage.removeItem(STORAGE_KEYS.USER);
  updateAuthUI();
  showToast("Signed out", "info");
}

function initAuth() {
  updateAuthUI();

  document.querySelectorAll(".role-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const role = btn.dataset.role;
      const creds = DEMO_CREDENTIALS[role];
      if (creds) {
        performLogin(creds);
      }
    });
  });

  document.getElementById("logoutBtn")?.addEventListener("click", logout);

  const modal = document.getElementById("loginModal");
  document.getElementById("openLoginModalBtn")?.addEventListener("click", () => {
    modal?.classList.remove("hidden");
  });
  document.getElementById("closeLoginModalBtn")?.addEventListener("click", () => {
    modal?.classList.add("hidden");
  });

  document.getElementById("customLoginForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const username = document.getElementById("loginUsername").value.trim();
    const password = document.getElementById("loginPassword").value;
    const role = document.getElementById("loginRole").value;
    await performLogin({ username, password, role });
    modal?.classList.add("hidden");
  });
}

/* -------------------------------------------------------------------------- */
/* View Data Loader                                                           */
/* -------------------------------------------------------------------------- */

function loadViewData(viewName) {
  switch (viewName) {
    case "overview":
      loadOverviewMetrics();
      break;
    case "languages":
      loadLanguages();
      break;
    case "tm":
      loadTM();
      break;
    case "approvals":
      loadApprovals();
      break;
    case "glossary":
      loadGlossary();
      break;
    case "models":
      loadModels();
      break;
    case "agents":
      loadAgents();
      break;
    case "audit":
      loadAuditAndLogs();
      break;
    case "tester":
      break;
    default:
      break;
  }
}

/* -------------------------------------------------------------------------- */
/* 1. Overview & Metrics                                                      */
/* -------------------------------------------------------------------------- */

async function loadOverviewMetrics() {
  try {
    const data = await apiFetch("/metrics");
    const m = data.metrics || data;

    const l1 = Number(m.l1_hits ?? m.cache?.l1_hits ?? m.cache?.l1 ?? 0);
    const l2 = Number(m.l2_hits ?? m.cache?.l2_hits ?? m.cache?.l2 ?? 0);
    const l3 = Number(m.l3_hits ?? m.cache?.l3_hits ?? m.cache?.l3 ?? 0);
    const aiCalls = Number(m.ai_calls ?? m.ai_translations ?? 0);
    const totalHits = l1 + l2 + l3;
    const totalRequests = Number(m.total_requests ?? (totalHits + aiCalls || 0));

    const hitRate =
      m.cache_hit_rate != null
        ? Number(m.cache_hit_rate)
        : totalRequests > 0
        ? (totalHits / totalRequests) * 100
        : 0;
    const avgLatency = Number(m.avg_latency_ms ?? m.average_latency_ms ?? 0);
    const connectedAgents = Number(m.connected_agents ?? m.agents_count ?? 0);

    document.getElementById("kpiCacheHitRate").textContent = `${hitRate.toFixed(1)}%`;
    document.getElementById("kpiAvgLatency").textContent = `${avgLatency.toFixed(1)} ms`;
    document.getElementById("kpiAiCalls").textContent = aiCalls.toLocaleString();
    document.getElementById("kpiConnectedAgents").textContent = connectedAgents.toLocaleString();

    const denom = totalHits > 0 ? totalHits : 1;
    const l1Pct = totalHits > 0 ? (l1 / denom) * 100 : 0;
    const l2Pct = totalHits > 0 ? (l2 / denom) * 100 : 0;
    const l3Pct = totalHits > 0 ? (l3 / denom) * 100 : 0;

    document.getElementById("l1StatsText").textContent = `${l1} hits (${l1Pct.toFixed(0)}%)`;
    document.getElementById("l2StatsText").textContent = `${l2} hits (${l2Pct.toFixed(0)}%)`;
    document.getElementById("l3StatsText").textContent = `${l3} hits (${l3Pct.toFixed(0)}%)`;
    document.getElementById("l1Bar").style.width = `${l1Pct}%`;
    document.getElementById("l2Bar").style.width = `${l2Pct}%`;
    document.getElementById("l3Bar").style.width = `${l3Pct}%`;

    document.getElementById("metricTotalRequests").textContent = totalRequests.toLocaleString();
    document.getElementById("metricTotalTm").textContent = Number(m.tm_entries ?? m.total_tm_entries ?? 0).toLocaleString();
    document.getElementById("metricGlossaryCount").textContent = Number(m.glossary_rules ?? 0).toLocaleString();
    document.getElementById("metricPiiMasked").textContent = Number(m.pii_masked_count ?? m.pii_masked ?? 0).toLocaleString();
  } catch (err) {
    showToast(`Failed to load metrics: ${err.message}`, "error");
  }
}

function initOverview() {
  document.getElementById("autoRefreshToggle")?.addEventListener("change", (e) => {
    if (state.autoRefreshTimer) {
      clearInterval(state.autoRefreshTimer);
      state.autoRefreshTimer = null;
    }
    if (e.target.checked) {
      state.autoRefreshTimer = setInterval(() => {
        if (state.activeView === "overview") {
          loadOverviewMetrics();
        }
      }, 10000);
    }
  });
}

/* -------------------------------------------------------------------------- */
/* 2. Languages & Locales                                                     */
/* -------------------------------------------------------------------------- */

const LANGUAGE_LABELS = {
  es: "Spanish",
  hi: "Hindi",
  ar: "Arabic",
  de: "German",
  fr: "French",
};

async function loadLanguages() {
  const tbody = document.getElementById("languagesTableBody");
  try {
    const data = await apiFetch("/languages");
    const list = Array.isArray(data) ? data : data.languages || [];
    state.languages = list;

    if (!list.length) {
      tbody.innerHTML = '<tr><td colspan="5" class="empty-cell">No target languages configured.</td></tr>';
      return;
    }

    tbody.innerHTML = list
      .map((lang) => {
        const code = lang.code || lang.lang || lang.locale || "";
        const name = lang.name || LANGUAGE_LABELS[code] || code.toUpperCase();
        const isRtl = Boolean(lang.rtl || lang.direction === "RTL" || code === "ar");
        const enabled = lang.enabled !== false;
        return `
          <tr>
            <td class="mono"><strong>${escapeHtml(code)}</strong></td>
            <td>${escapeHtml(name)}</td>
            <td>
              <span class="badge ${isRtl ? "badge-rtl" : "badge-neutral"}">
                ${isRtl ? "RTL" : "LTR"}
              </span>
            </td>
            <td>
              <span class="badge ${enabled ? "badge-success" : "badge-warning"}">
                ${enabled ? "Enabled" : "Disabled"}
              </span>
            </td>
            <td>
              <label class="switch" title="Toggle ${escapeHtml(code)}">
                <input type="checkbox" class="lang-toggle-cb" data-code="${escapeHtml(code)}" ${enabled ? "checked" : ""} />
                <span class="slider"></span>
              </label>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll(".lang-toggle-cb").forEach((cb) => {
      cb.addEventListener("change", async (e) => {
        const code = e.target.dataset.code;
        const enabled = e.target.checked;
        try {
          await apiFetch("/languages", {
            method: "POST",
            body: JSON.stringify({ code, enabled }),
          });
          showToast(`Language "${code}" ${enabled ? "enabled" : "disabled"}`, "success");
          loadLanguages();
        } catch (err) {
          e.target.checked = !enabled;
          showToast(`Failed to update language: ${err.message}`, "error");
        }
      });
    });
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="5" class="empty-cell">Error: ${escapeHtml(err.message)}</td></tr>`;
  }
}

/* -------------------------------------------------------------------------- */
/* 3. Translation Memory                                                      */
/* -------------------------------------------------------------------------- */

function statusBadgeClass(status) {
  switch (status) {
    case "Locked":
      return "badge-accent";
    case "Approved":
      return "badge-success";
    case "Pending Review":
      return "badge-warning";
    case "Auto-Translated":
    default:
      return "badge-info";
  }
}

async function fetchTmEntries() {
  const data = await apiFetch("/tm");
  const entries = Array.isArray(data) ? data : data.entries || data.items || [];
  state.tmEntries = entries;
  updatePendingBadge(entries);
  return entries;
}

function updatePendingBadge(entries) {
  const pendingCount = entries.filter(
    (e) => e.status === "Auto-Translated" || e.status === "Pending Review"
  ).length;
  const badge = document.getElementById("pendingApprovalsBadge");
  if (!badge) return;
  badge.textContent = String(pendingCount);
  badge.classList.toggle("hidden", pendingCount === 0);
}

async function loadTM() {
  const tbody = document.getElementById("tmTableBody");
  try {
    const entries = await fetchTmEntries();
    renderTMTable(entries);
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Error: ${escapeHtml(err.message)}</td></tr>`;
  }
}

function renderTMTable(entries) {
  const tbody = document.getElementById("tmTableBody");
  const q = (document.getElementById("tmSearchInput")?.value || "").trim().toLowerCase();
  const statusFilter = document.getElementById("tmStatusFilter")?.value || "";
  const langFilter = document.getElementById("tmLangFilter")?.value || "";

  const filtered = entries.filter((item) => {
    if (statusFilter && item.status !== statusFilter) return false;
    if (langFilter && item.target_lang !== langFilter) return false;
    if (q) {
      const hay = `${item.source_text} ${item.translated_text} ${item.app_context || ""}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  if (!filtered.length) {
    tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">No matching Translation Memory entries.</td></tr>';
    return;
  }

  tbody.innerHTML = filtered
    .map((entry) => {
      const isRtl = entry.target_lang === "ar";
      const isLocked = entry.status === "Locked";
      const isApproved = entry.status === "Approved";
      return `
        <tr>
          <td><strong>${escapeHtml(entry.source_text)}</strong></td>
          <td class="mono">${escapeHtml(entry.target_lang)}</td>
          <td dir="${isRtl ? "rtl" : "ltr"}">${escapeHtml(entry.translated_text)}</td>
          <td><span class="badge ${statusBadgeClass(entry.status)}">${escapeHtml(entry.status)}</span></td>
          <td class="muted">${escapeHtml(entry.app_context || "global")}</td>
          <td class="mono">${escapeHtml(entry.hit_count ?? 0)}</td>
          <td>
            <div class="action-row">
              <button class="btn btn-sm btn-success tm-status-btn" data-id="${escapeHtml(entry.id)}" data-status="Approved" ${isApproved || isLocked ? "disabled" : ""}>Approve</button>
              <button class="btn btn-sm btn-secondary tm-status-btn" data-id="${escapeHtml(entry.id)}" data-status="Locked" ${isLocked ? "disabled" : ""}>Lock</button>
            </div>
          </td>
        </tr>
      `;
    })
    .join("");

  tbody.querySelectorAll(".tm-status-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      await updateTMStatus(btn.dataset.id, btn.dataset.status);
      loadTM();
    });
  });
}

async function updateTMStatus(id, status) {
  try {
    await apiFetch(`/tm/${encodeURIComponent(id)}/status`, {
      method: "POST",
      body: JSON.stringify({ status }),
    });
    showToast(`TM entry updated to "${status}"`, "success");
  } catch (err) {
    showToast(`Failed to update TM status: ${err.message}`, "error");
    throw err;
  }
}

function initTM() {
  document.getElementById("tmFilterBtn")?.addEventListener("click", () => renderTMTable(state.tmEntries));
  document.getElementById("tmSearchInput")?.addEventListener("input", () => renderTMTable(state.tmEntries));
  document.getElementById("tmStatusFilter")?.addEventListener("change", () => renderTMTable(state.tmEntries));
  document.getElementById("tmLangFilter")?.addEventListener("change", () => renderTMTable(state.tmEntries));

  document.getElementById("tmExportBtn")?.addEventListener("click", async () => {
    try {
      const csvText = await apiFetch("/tm/export");
      const blob = new Blob([typeof csvText === "string" ? csvText : JSON.stringify(csvText)], {
        type: "text/csv;charset=utf-8;",
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "translation_memory.csv";
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      showToast("Exported Translation Memory CSV", "success");
    } catch (err) {
      showToast(`Export failed: ${err.message}`, "error");
    }
  });

  document.getElementById("tmImportInput")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const formData = new FormData();
      formData.append("file", file);
      await apiFetch("/tm/import", {
        method: "POST",
        body: formData,
      });
      showToast(`Imported CSV "${file.name}"`, "success");
      loadTM();
    } catch (err) {
      showToast(`Import failed: ${err.message}`, "error");
    } finally {
      e.target.value = "";
    }
  });
}

/* -------------------------------------------------------------------------- */
/* 4. Approval Workflows                                                      */
/* -------------------------------------------------------------------------- */

async function loadApprovals() {
  const tbody = document.getElementById("approvalsTableBody");
  state.selectedApprovals.clear();
  updateBatchApproveButton();

  try {
    const entries = await fetchTmEntries();
    const queue = entries.filter(
      (e) => e.status === "Auto-Translated" || e.status === "Pending Review"
    );

    if (!queue.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">Approval queue is empty. All translations are signed off!</td></tr>';
      return;
    }

    tbody.innerHTML = queue
      .map((entry) => {
        const isRtl = entry.target_lang === "ar";
        return `
          <tr>
            <td><input type="checkbox" class="approval-row-cb" data-id="${escapeHtml(entry.id)}" /></td>
            <td><strong>${escapeHtml(entry.source_text)}</strong></td>
            <td class="mono">${escapeHtml(entry.target_lang)}</td>
            <td dir="${isRtl ? "rtl" : "ltr"}">${escapeHtml(entry.translated_text)}</td>
            <td><span class="badge ${statusBadgeClass(entry.status)}">${escapeHtml(entry.status)}</span></td>
            <td class="muted">${escapeHtml(entry.app_context || "global")}</td>
            <td>
              <div class="action-row">
                <button class="btn btn-sm btn-success approval-action-btn" data-id="${escapeHtml(entry.id)}" data-status="Approved">Approve</button>
                <button class="btn btn-sm btn-primary approval-action-btn" data-id="${escapeHtml(entry.id)}" data-status="Locked">Approve &amp; Lock</button>
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll(".approval-row-cb").forEach((cb) => {
      cb.addEventListener("change", (e) => {
        const id = e.target.dataset.id;
        if (e.target.checked) state.selectedApprovals.add(id);
        else state.selectedApprovals.delete(id);
        updateBatchApproveButton();
      });
    });

    tbody.querySelectorAll(".approval-action-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        await updateTMStatus(btn.dataset.id, btn.dataset.status);
        loadApprovals();
      });
    });
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Error: ${escapeHtml(err.message)}</td></tr>`;
  }
}

function updateBatchApproveButton() {
  const btn = document.getElementById("batchApproveBtn");
  if (!btn) return;
  const count = state.selectedApprovals.size;
  btn.textContent = `Approve Selected (${count})`;
  btn.disabled = count === 0;
}

function initApprovals() {
  document.getElementById("approvalSelectAll")?.addEventListener("change", (e) => {
    const checked = e.target.checked;
    state.selectedApprovals.clear();
    document.querySelectorAll(".approval-row-cb").forEach((cb) => {
      cb.checked = checked;
      if (checked) state.selectedApprovals.add(cb.dataset.id);
    });
    updateBatchApproveButton();
  });

  document.getElementById("batchApproveBtn")?.addEventListener("click", async () => {
    const ids = Array.from(state.selectedApprovals);
    if (!ids.length) return;
    for (const id of ids) {
      await updateTMStatus(id, "Approved");
    }
    loadApprovals();
  });
}

/* -------------------------------------------------------------------------- */
/* 5. Enterprise Glossary                                                     */
/* -------------------------------------------------------------------------- */

async function loadGlossary() {
  const tbody = document.getElementById("glossaryTableBody");
  try {
    const data = await apiFetch("/glossary");
    const rules = Array.isArray(data) ? data : data.rules || data.items || [];
    state.glossaryRules = rules;

    if (!rules.length) {
      tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">No glossary rules defined.</td></tr>';
      return;
    }

    tbody.innerHTML = rules
      .map((rule) => {
        const isDnt = rule.rule_type === "DNT";
        const active = rule.active !== false;
        return `
          <tr>
            <td><strong>${escapeHtml(rule.source_term)}</strong></td>
            <td><span class="badge ${isDnt ? "badge-warning" : "badge-accent"}">${escapeHtml(rule.rule_type)}</span></td>
            <td class="mono">${escapeHtml(rule.target_lang || "*")}</td>
            <td>${isDnt ? '<span class="muted">(preserved)</span>' : escapeHtml(rule.target_term || "")}</td>
            <td>${escapeHtml(rule.domain || "general")}</td>
            <td><span class="badge ${active ? "badge-success" : "badge-neutral"}">${active ? "Active" : "Inactive"}</span></td>
            <td>
              <button class="btn btn-sm btn-danger glossary-delete-btn" data-id="${escapeHtml(rule.id)}">Delete</button>
            </td>
          </tr>
        `;
      })
      .join("");

    tbody.querySelectorAll(".glossary-delete-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        try {
          await apiFetch(`/glossary/${encodeURIComponent(id)}`, { method: "DELETE" });
          showToast("Glossary rule deleted", "success");
          loadGlossary();
        } catch (err) {
          showToast(`Failed to delete rule: ${err.message}`, "error");
        }
      });
    });
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Error: ${escapeHtml(err.message)}</td></tr>`;
  }
}

function initGlossary() {
  const ruleTypeEl = document.getElementById("glossaryRuleType");
  const targetTermEl = document.getElementById("glossaryTargetTerm");

  const syncTargetTermState = () => {
    const isDnt = ruleTypeEl?.value === "DNT";
    if (targetTermEl) {
      targetTermEl.disabled = isDnt;
      if (isDnt) targetTermEl.value = "";
    }
  };
  ruleTypeEl?.addEventListener("change", syncTargetTermState);
  syncTargetTermState();

  document.getElementById("glossaryAddForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const ruleType = document.getElementById("glossaryRuleType").value;
    const sourceTerm = document.getElementById("glossarySourceTerm").value.trim();
    const targetLang = document.getElementById("glossaryTargetLang").value;
    const targetTerm = document.getElementById("glossaryTargetTerm").value.trim();
    const domain = document.getElementById("glossaryDomain").value.trim() || "general";

    if (ruleType === "FORCED" && !targetTerm) {
      showToast("Target Term is required for FORCED rules", "warning");
      return;
    }

    try {
      await apiFetch("/glossary", {
        method: "POST",
        body: JSON.stringify({
          source_term: sourceTerm,
          rule_type: ruleType,
          target_lang: targetLang,
          target_term: targetTerm,
          domain,
          active: true,
        }),
      });
      showToast(`Added ${ruleType} rule for "${sourceTerm}"`, "success");
      e.target.reset();
      syncTargetTermState();
      loadGlossary();
    } catch (err) {
      showToast(`Failed to add rule: ${err.message}`, "error");
    }
  });
}

/* -------------------------------------------------------------------------- */
/* 6. AI Model Management                                                     */
/* -------------------------------------------------------------------------- */

async function loadModels() {
  try {
    const data = await apiFetch("/models");
    const cfg = data.config || data;
    const tier = cfg.routing_tier || cfg.tier || "fast";
    const budget = Number(cfg.token_budget ?? 500000);
    const used = Number(cfg.tokens_used ?? 0);
    const modelName = cfg.primary_model || cfg.model || (tier === "high_accuracy" ? "gemini-2.5-pro" : "gemini-2.5-flash");

    document.getElementById("routingTierSelect").value = tier;
    document.getElementById("tokenBudgetInput").value = String(budget);
    document.getElementById("currentTierBadge").textContent = tier;
    document.getElementById("modelActiveTier").textContent = tier;
    document.getElementById("modelPrimaryName").textContent = modelName;
    document.getElementById("modelTokensUsed").textContent = used.toLocaleString();
    document.getElementById("modelTokenBudget").textContent = budget.toLocaleString();

    const pct = budget > 0 ? Math.min(100, (used / budget) * 100) : 0;
    document.getElementById("budgetPctText").textContent = `${pct.toFixed(1)}%`;
    document.getElementById("budgetBar").style.width = `${pct}%`;
  } catch (err) {
    showToast(`Failed to load model settings: ${err.message}`, "error");
  }
}

function initModels() {
  document.getElementById("modelsForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const routing_tier = document.getElementById("routingTierSelect").value;
    const token_budget = Number(document.getElementById("tokenBudgetInput").value);

    try {
      await apiFetch("/models", {
        method: "POST",
        body: JSON.stringify({ routing_tier, token_budget }),
      });
      showToast(`Saved AI model configuration (${routing_tier})`, "success");
      loadModels();
    } catch (err) {
      showToast(`Failed to save model settings: ${err.message}`, "error");
    }
  });
}

/* -------------------------------------------------------------------------- */
/* 7. Connected Apps & Agents                                                 */
/* -------------------------------------------------------------------------- */

async function loadAgents() {
  const tbody = document.getElementById("agentsTableBody");
  try {
    const data = await apiFetch("/agents");
    const agents = Array.isArray(data) ? data : data.agents || [];
    state.agents = agents;

    if (!agents.length) {
      tbody.innerHTML = '<tr><td colspan="6" class="empty-cell">No agents currently connected.</td></tr>';
      return;
    }

    tbody.innerHTML = agents
      .map((agent) => {
        const status = agent.status || "online";
        const isOnline = status.toLowerCase() === "online" || status.toLowerCase() === "active";
        return `
          <tr>
            <td class="mono">${escapeHtml(agent.agent_id || agent.id || agent.window_id || "--")}</td>
            <td><strong>${escapeHtml(agent.app_name || agent.application || "Unknown App")}</strong></td>
            <td><span class="badge badge-info">${escapeHtml(agent.adapter_type || "visual")}</span></td>
            <td><span class="badge ${isOnline ? "badge-success" : "badge-warning"}">${escapeHtml(status)}</span></td>
            <td class="mono">${escapeHtml(agent.target_lang || "--")}</td>
            <td class="muted">${escapeHtml(agent.last_heartbeat || agent.updated_at || "--")}</td>
          </tr>
        `;
      })
      .join("");
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-cell">Error: ${escapeHtml(err.message)}</td></tr>`;
  }
}

/* -------------------------------------------------------------------------- */
/* 8. Observability & Audit                                                   */
/* -------------------------------------------------------------------------- */

async function loadAuditAndLogs() {
  await Promise.all([loadAuditEvents(), loadErrorLogs()]);
}

async function loadAuditEvents() {
  const tbody = document.getElementById("auditTableBody");
  try {
    const data = await apiFetch("/audit");
    const events = Array.isArray(data) ? data : data.events || data.audit || [];
    state.auditEvents = events;
    renderAuditTable(events);
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="6" class="empty-cell">Error: ${escapeHtml(err.message)}</td></tr>`;
  }
}

function renderAuditTable(events) {
  const tbody = document.getElementById("auditTableBody");
  const q = (document.getElementById("auditSearchInput")?.value || "").trim().toLowerCase();

  const filtered = events.filter((ev) => {
    if (!q) return true;
    const hay = `${ev.actor} ${ev.role} ${ev.action} ${ev.resource_type} ${ev.resource_id} ${ev.details || ""}`.toLowerCase();
    return hay.includes(q);
  });

  if (!filtered.length) {
    tbody.innerHTML = '<tr><td colspan="6" class="empty-cell">No audit events recorded.</td></tr>';
    return;
  }

  tbody.innerHTML = filtered
    .map(
      (ev) => `
      <tr>
        <td class="mono">${escapeHtml(ev.timestamp)}</td>
        <td><strong>${escapeHtml(ev.actor)}</strong></td>
        <td><span class="badge badge-neutral">${escapeHtml(ev.role)}</span></td>
        <td class="mono">${escapeHtml(ev.action)}</td>
        <td class="mono">${escapeHtml(ev.resource_type)}:${escapeHtml(ev.resource_id)}</td>
        <td class="muted">${escapeHtml(ev.details || "")}</td>
      </tr>
    `
    )
    .join("");
}

async function loadErrorLogs() {
  const tbody = document.getElementById("logsTableBody");
  try {
    const data = await apiFetch("/logs");
    const logs = Array.isArray(data) ? data : data.logs || [];
    state.logs = logs;
    renderLogsTable(logs);
  } catch (err) {
    tbody.innerHTML = `<tr><td colspan="4" class="empty-cell">Error: ${escapeHtml(err.message)}</td></tr>`;
  }
}

function renderLogsTable(logs) {
  const tbody = document.getElementById("logsTableBody");
  const levelFilter = document.getElementById("logLevelFilter")?.value || "";

  const filtered = logs.filter((log) => {
    if (levelFilter && String(log.level || "").toUpperCase() !== levelFilter) return false;
    return true;
  });

  if (!filtered.length) {
    tbody.innerHTML = '<tr><td colspan="4" class="empty-cell">No logs matching filter.</td></tr>';
    return;
  }

  tbody.innerHTML = filtered
    .map((log) => {
      const level = String(log.level || "INFO").toUpperCase();
      const cls = level === "ERROR" ? "badge-danger" : level === "WARN" ? "badge-warning" : "badge-info";
      return `
        <tr>
          <td class="mono">${escapeHtml(log.timestamp)}</td>
          <td><span class="badge ${cls}">${escapeHtml(level)}</span></td>
          <td class="mono">${escapeHtml(log.component || "core_engine")}</td>
          <td>${escapeHtml(log.message || "")}</td>
        </tr>
      `;
    })
    .join("");
}

function initAudit() {
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.auditTab;
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".audit-panel").forEach((p) => p.classList.toggle("active", p.id === target));
    });
  });

  document.getElementById("auditSearchInput")?.addEventListener("input", () => renderAuditTable(state.auditEvents));
  document.getElementById("logLevelFilter")?.addEventListener("change", () => renderLogsTable(state.logs));
}

/* -------------------------------------------------------------------------- */
/* 9. Live Delta Tester                                                       */
/* -------------------------------------------------------------------------- */

function initTester() {
  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById("testerBlocksInput").value = [
        "View Document",
        "Employee ID: EMP-1042",
        "Purchase Order",
      ].join("\n");
    });
  });

  document.getElementById("deltaTesterForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const targetLang = document.getElementById("testerTargetLang").value;
    const appName = document.getElementById("testerAppName").value.trim() || "SAP ERP";
    const lines = document
      .getElementById("testerBlocksInput")
      .value.split(/\r?\n/)
      .map((s) => s.trim())
      .filter(Boolean);

    if (!lines.length) {
      showToast("Enter at least one UI text block to test", "warning");
      return;
    }

    const requestPayload = {
      window: {
        window_id: "win-admin-tester",
        app_name: appName,
        process_name: "admin_tester.exe",
        title: `${appName} — Live Delta Tester`,
        dpi_scale: 1.0,
        adapter_type: "visual",
      },
      target_lang: targetLang,
      source_lang: "en",
      blocks: lines.map((text, idx) => ({
        block_id: `blk-${idx + 1}`,
        text,
        bbox: { x: 20, y: 20 + idx * 36, width: 240, height: 28 },
        font_size: 14,
        text_color: "#111111",
        bg_color: "#FFFFFF",
        confidence: 0.99,
        direction: "LTR",
      })),
      frame_hash: `tester-${Date.now()}`,
    };

    const runBtn = document.getElementById("runDeltaTestBtn");
    runBtn.disabled = true;

    try {
      const response = await apiFetch("/translate/delta", {
        method: "POST",
        body: JSON.stringify(requestPayload),
      });
      renderDeltaTestResult(response);
      showToast("Delta translation completed", "success");
    } catch (err) {
      showToast(`Delta test failed: ${err.message}`, "error");
    } finally {
      runBtn.disabled = false;
    }
  });
}

function tierBadgeClass(tier) {
  switch (tier) {
    case "L1":
    case "L2":
    case "L3":
      return "badge-success";
    case "GLOSSARY":
      return "badge-accent";
    case "AI":
    default:
      return "badge-info";
  }
}

function renderDeltaTestResult(res) {
  const summaryEl = document.getElementById("testerSummaryBadges");
  const listEl = document.getElementById("testerResultsList");
  const rawEl = document.getElementById("testerRawJson");

  const blocks = res.blocks || [];
  const totalLatency = Number(res.total_latency_ms ?? 0).toFixed(1);
  const cacheHits = Number(res.cache_hits ?? 0);
  const aiCalls = Number(res.ai_calls ?? 0);

  summaryEl.innerHTML = `
    <span class="badge badge-info">${escapeHtml(totalLatency)} ms</span>
    <span class="badge badge-success">Cache Hits: ${escapeHtml(cacheHits)}</span>
    <span class="badge badge-warning">AI Calls: ${escapeHtml(aiCalls)}</span>
  `;

  if (!blocks.length) {
    listEl.innerHTML = '<div class="empty-cell">No translated blocks returned.</div>';
  } else {
    listEl.innerHTML = blocks
      .map((blk) => {
        const tier = blk.source_tier || "AI";
        const isRtl = blk.direction === "RTL" || res.target_lang === "ar";
        return `
          <div class="delta-block-card">
            <div class="delta-block-top">
              <span class="delta-source">Source: <code>${escapeHtml(blk.source_text)}</code></span>
              <div class="badge-group">
                <span class="badge ${tierBadgeClass(tier)}">Tier: ${escapeHtml(tier)}</span>
                <span class="badge ${blk.pii_masked ? "badge-warning" : "badge-neutral"}">
                  ${blk.pii_masked ? "PII Masked" : "No PII"}
                </span>
                ${blk.glossary_applied ? '<span class="badge badge-accent">Glossary</span>' : ""}
                <span class="badge ${isRtl ? "badge-rtl" : "badge-neutral"}">${escapeHtml(blk.direction || (isRtl ? "RTL" : "LTR"))}</span>
                <span class="badge badge-neutral">${Number(blk.latency_ms ?? 0).toFixed(1)} ms</span>
              </div>
            </div>
            <div class="delta-translated" dir="${isRtl ? "rtl" : "ltr"}">
              ${escapeHtml(blk.translated_text)}
            </div>
          </div>
        `;
      })
      .join("");
  }

  rawEl.textContent = JSON.stringify(res, null, 2);
}

/* -------------------------------------------------------------------------- */
/* Bootstrap                                                                  */
/* -------------------------------------------------------------------------- */

document.addEventListener("DOMContentLoaded", () => {
  initTheme();
  initAuth();
  initOverview();
  initTM();
  initApprovals();
  initGlossary();
  initModels();
  initAudit();
  initTester();
  initNavigation();
});
