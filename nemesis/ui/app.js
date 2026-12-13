const NAV_LABELS = {
  live: "Live Control Room",
  files: "Project Files",
  tickets: "Tickets & Plan List",
  diffs: "Code Diffs",
  ledger: "Immutable Ledger",
  canary: "Canary & CI/CD",
  systems: "Systems & 16GB Broker",
  policy: "Guardrails Policy",
  support: "Raise Project Ticket",
  rbac: "RBAC Users",
  settings: "Project Settings",
};

let currentUser = null;
let activeProjectId = null;
let currentProject = null;
let projectTree = null;
let activeFile = "";
let activeSection = "live";
let eventSource = null;

async function api(path, opts = {}) {
  const headers = new Headers(opts.headers || {});
  if (!headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (activeProjectId) headers.set("X-Nemesis-Project", activeProjectId);
  const res = await fetch(path, { ...opts, credentials: "same-origin", headers });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function el(id) { return document.getElementById(id); }

function showSetupError(message) {
  const box = el("setup-error");
  box.textContent = message;
  box.classList.remove("hidden");
}

function clearSetupError() {
  el("setup-error").classList.add("hidden");
  el("setup-error").textContent = "";
}

async function runSetupAction(action) {
  clearSetupError();
  try {
    await action();
  } catch (err) {
    showSetupError(err instanceof Error ? err.message : String(err));
  }
}

function showAppError(message) {
  const box = el("app-error");
  box.textContent = message;
  box.classList.remove("hidden");
}

function clearAppError() {
  el("app-error").classList.add("hidden");
  el("app-error").textContent = "";
}

async function runAction(action) {
  clearAppError();
  try {
    await action();
  } catch (err) {
    showAppError(err instanceof Error ? err.message : String(err));
  }
}

function tierTag(tier) {
  return `<span class="tag t${tier}">Tier ${tier}</span>`;
}

function renderNav() {
  const nav = el("nav-links");
  nav.innerHTML = "";
  const allowed = [...new Set([
    ...(currentUser.sections || ["live"]),
    "files",
    ...(currentUser.permissions.includes("*") ? ["settings"] : []),
  ])];
  if (!allowed.includes(activeSection)) activeSection = allowed[0];
  for (const key of allowed) {
    const btn = document.createElement("button");
    btn.className = `nav-btn ${key === activeSection ? "active" : ""}`;
    btn.textContent = NAV_LABELS[key] || key;
    btn.onclick = () => switchSection(key);
    nav.appendChild(btn);
  }
  for (const key of Object.keys(NAV_LABELS)) {
    const sec = el(`sec-${key}`);
    if (sec) sec.classList.toggle("hidden", key !== activeSection);
  }
}

function switchSection(key) {
  activeSection = key;
  renderNav();
  refreshActiveSection();
}

function updateLiveBanner(act) {
  const pill = el("phase-pill");
  const phase = (act.phase || "idle").toLowerCase();
  pill.className = `pill ${phase}`;
  pill.textContent = `PHASE: ${phase.toUpperCase()}`;
  el("live-ticket").textContent = act.ticket_id ? `${act.ticket_id} (${act.stage})` : "No active ticket";
  el("live-detail").textContent = act.active_file ? `${act.detail} — ${act.active_file}` : (act.detail || "");
  if (act.active_file) activeFile = act.active_file;
  highlightActiveFile();
}

function appendFeed(evt) {
  const feed = el("sse-feed");
  if (!feed) return;
  const div = document.createElement("div");
  div.className = "feed-item";
  const ticket = evt.work_item_id || evt.ticket_id || "-";
  const file = evt.file_path ? ` <code>${evt.file_path}</code>` : "";
  const lines = evt.old_start ? ` <span class="mono">L${evt.old_start}-${evt.old_end}</span>` : "";
  div.innerHTML = `<strong>${evt.event_type || evt.type}</strong> <span class="mono">${ticket}</span>${file}${lines} <div class="muted">${evt.timestamp_utc || ""}</div>`;
  feed.prepend(div);
  while (feed.children.length > 40) feed.removeChild(feed.lastChild);
}

function startSSE() {
  if (eventSource) eventSource.close();
  eventSource = new EventSource(`/api/events?project_id=${encodeURIComponent(activeProjectId)}`);
  eventSource.onmessage = (msg) => {
    try {
      const data = JSON.parse(msg.data);
      if (data.type === "ACTIVITY") updateLiveBanner(data);
      else appendFeed(data);
      if (activeSection === "live" || activeSection === "tickets") refreshActiveSection();
    } catch (err) {
      showAppError(`Live update could not be read: ${err.message}`);
    }
  };
  eventSource.onerror = () => { el("sse-indicator").textContent = "● LIVE UPDATES RECONNECTING"; };
  eventSource.onopen = () => { el("sse-indicator").textContent = "● SSE LIVE"; };
}

async function showProjectPicker(user) {
  currentUser = user;
  activeProjectId = null;
  currentProject = null;
  el("login-view").classList.add("hidden");
  el("app-view").classList.add("hidden");
  el("project-picker-view").classList.remove("hidden");
  el("setup-user-name").textContent = user.display_name || user.username;
  document.querySelector(".import-card").classList.toggle("hidden", !user.permissions.includes("*"));
  await loadProjects();
}

async function loadProjects() {
  clearSetupError();
  try {
    const data = await api("/api/projects");
    const grid = el("projects-grid");
    grid.replaceChildren();
    el("projects-empty").classList.toggle("hidden", data.projects.length > 0);
    for (const project of data.projects) {
      const card = document.createElement("button");
      card.type = "button";
      card.className = "project-card";
      const name = document.createElement("strong");
      name.textContent = project.name;
      const path = document.createElement("span");
      path.className = "project-card-path";
      path.textContent = project.path;
      const status = document.createElement("span");
      status.className = `project-card-status ${project.available ? "success" : "warning"}`;
      status.textContent = project.available ? "Ready" : (project.error || "Path unavailable");
      card.append(name, path, status);
      card.disabled = !project.available;
      card.addEventListener("click", () => openProject(project));
      grid.appendChild(card);
    }
  } catch (err) {
    showSetupError(err.message);
  }
}

function renderProjectVerification(project) {
  const box = el("project-verification");
  box.classList.remove("hidden");
  box.innerHTML = `
    <div class="verification-heading"><span class="status-dot success"></span><strong>Project verified</strong></div>
    <dl>
      <div><dt>Directory</dt><dd>${escapeHtml(project.path)}</dd></div>
      <div><dt>Files found</dt><dd>${project.files}${project.files_truncated ? "+" : ""}</dd></div>
      <div><dt>Git repository</dt><dd>${project.git_repository ? "Detected" : "Not detected"}</dd></div>
      <div><dt>Logs</dt><dd>${project.logs.length ? project.logs.map(escapeHtml).join(", ") : "No logs found"}</dd></div>
    </dl>
    ${project.already_added ? '<p class="muted">This project is already on your dashboard. Open it from Your projects.</p>' : ""}
  `;
  el("project-add-btn").disabled = project.already_added;
  el("project-add-btn").textContent = project.already_added ? "Already added" : "Add project to dashboard";
}

async function loadProjectFiles() {
  if (!currentProject) return;
  const result = await api(`/api/projects/${encodeURIComponent(currentProject.id)}/files`);
  projectTree = result.tree;
  const container = el("project-tree");
  container.replaceChildren();
  renderTreeNode(projectTree, container, true);
  el("project-tree-summary").textContent =
    `${result.files}${result.truncated ? "+" : ""} files · source tree excludes dependencies, build output, and version-control metadata`;
  highlightActiveFile();
}

function renderTreeNode(node, container, isRoot) {
  if (node.type === "directory") {
    const details = document.createElement("details");
    details.className = "tree-directory";
    details.open = isRoot || node.path.split("/").length < 2;
    const summary = document.createElement("summary");
    summary.textContent = node.name;
    details.appendChild(summary);
    const children = document.createElement("div");
    children.className = "tree-children";
    for (const child of node.children || []) renderTreeNode(child, children, false);
    details.appendChild(children);
    container.appendChild(details);
    return;
  }
  const file = document.createElement("div");
  file.className = "tree-file";
  file.dataset.path = node.path;
  file.textContent = node.name;
  file.title = node.path;
  container.appendChild(file);
}

function highlightActiveFile() {
  const current = el("project-current-file");
  if (current) current.textContent = activeFile || "No file active";
  document.querySelectorAll(".tree-file").forEach((node) => {
    node.classList.toggle("active", node.dataset.path === activeFile);
  });
}

function openProject(project) {
  currentProject = project;
  activeProjectId = project.id;
  activeFile = "";
  activeSection = "files";
  el("project-picker-view").classList.add("hidden");
  el("app-view").classList.remove("hidden");
  el("active-project-name").textContent = project.name;
  el("active-project-path").textContent = project.path;
  enterApp(currentUser);
}

async function loadOverview() {
  const data = await api("/api/overview");
  updateLiveBanner(data.activity);
  const st = data.stats;
  el("kpi-grid").innerHTML = `
    <div class="kpi"><div class="kpi-label">Total Tickets</div><div class="kpi-val">${st.total_tickets}</div></div>
    <div class="kpi"><div class="kpi-label">Ledger Events</div><div class="kpi-val">${st.total_events}</div></div>
    <div class="kpi"><div class="kpi-label">Awaiting Approval</div><div class="kpi-val">${st.by_status.AWAITING_APPROVAL || 0}</div></div>
    <div class="kpi"><div class="kpi-label">Host RAM Ceiling</div><div class="kpi-val">${data.budget.ceiling_gb} GB</div></div>
  `;
  const feed = el("sse-feed");
  if (feed.children.length === 0) {
    (data.recent_events || []).forEach(appendFeed);
  }
  if (currentUser.permissions.includes("*") || currentUser.permissions.includes("tickets:read")) {
    const t = await api("/api/tickets");
    el("live-tickets-mini").innerHTML = renderTicketsTableHtml(t.tickets.slice(0, 8));
  } else {
    el("live-tickets-mini").innerHTML = `<p class="muted">Ticket list restricted for role <strong>${currentUser.role}</strong>.</p>`;
  }
}

function renderTicketsTableHtml(tickets) {
  if (!tickets.length) return `<p class="muted">No tickets recorded yet.</p>`;
  return `<table><thead><tr><th>Ticket ID</th><th>Domain</th><th>Tier</th><th>Status</th><th>Commit</th></tr></thead><tbody>` +
    tickets.map(t => `<tr class="clickable" onclick="openTicket('${t.work_item_id}')">
      <td class="mono">${t.work_item_id}</td>
      <td>${t.work_domain}</td>
      <td>${tierTag(t.risk_tier)}</td>
      <td>${t.status}</td>
      <td class="mono">${t.target_commit_sha || t.base_commit_sha || "-"}</td>
    </tr>`).join("") + `</tbody></table>`;
}

async function loadTickets() {
  const status = el("ticket-filter").value;
  const data = await api(`/api/tickets${status ? `?status=${encodeURIComponent(status)}` : ""}`);
  el("tickets-table").innerHTML = renderTicketsTableHtml(data.tickets);
}

window.openTicket = function(ticketId) {
  return runAction(async () => {
    const data = await api(`/api/tickets/${ticketId}`);
    const t = data.ticket;
    el("modal-title").textContent = `${t.work_item_id} — ${t.status}`;
    const canDecide = currentUser.permissions.includes("*") || currentUser.permissions.includes("approvals:decide");
    const canRollback = currentUser.permissions.includes("*") || currentUser.permissions.includes("canary:write");
    let actions = "";
    if (t.status === "AWAITING_APPROVAL" && canDecide) {
      actions += `<button class="btn primary small" onclick="decideTicket('${t.work_item_id}','approve')">Approve &amp; Apply Patch</button> `;
      actions += `<button class="btn danger small" onclick="decideTicket('${t.work_item_id}','reject')">Reject</button> `;
    }
    if ((t.status === "DEPLOY_VERIFIED" || t.status === "REPLY_SENT") && canRollback) {
      actions += `<button class="btn danger small" onclick="rollbackTicket('${t.work_item_id}')">Trigger Rollback</button>`;
    }
    const eventsHtml = data.events.map(ev => {
      const lines = ev.old_start ? `Lines ${ev.old_start}-${ev.old_end} -> ${ev.new_start || ev.old_start}-${ev.new_end || ev.old_end}` : "";
      const diff = ev.unified_diff ? `<pre class="code-box">${escapeHtml(ev.unified_diff)}</pre>` : "";
      const request = ev.event_type === "TICKET_RAISED" ? `
        <div class="ticket-request">
          <strong>${escapeHtml(ev.metadata.subject || "")}</strong>
          <p>${escapeHtml(ev.metadata.body || "")}</p>
        </div>` : "";
      const proposal = ev.event_type === "PATCH_PROPOSED" ? `
        <div class="ticket-request">
          <strong>Proposed patch · Tier ${escapeHtml(String(ev.metadata.risk_tier || "?"))}</strong>
          <p>${escapeHtml(ev.metadata.summary || "")}</p>
          <p class="muted">${escapeHtml(ev.metadata.risk_reason || "")} · ${ev.metadata.files || 0} file(s), ${ev.metadata.lines || 0} line(s)</p>
        </div>` : "";
      const context = ev.event_type === "PROJECT_CONTEXT_READY" ? `
        <p class="muted">Context sent to model: ${(ev.metadata.files || []).map(file => `<code>${escapeHtml(file)}</code>`).join(", ")}</p>` : "";
      const validation = ["VALIDATION_PASSED", "VALIDATION_FAILED", "VALIDATION_SKIPPED", "VALIDATION_SUMMARY"].includes(ev.event_type)
        ? `<p>${escapeHtml(ev.metadata.check || ev.metadata.reason || "Project validation")}${ev.metadata.exit_code !== undefined ? ` · exit ${escapeHtml(String(ev.metadata.exit_code))}` : ""}</p>
          ${ev.metadata.command ? `<code>${escapeHtml(ev.metadata.command)}</code>` : ""}
          ${ev.metadata.output ? `<pre class="code-box">${escapeHtml(ev.metadata.output)}</pre>` : ""}
          ${ev.metadata.checks_run !== undefined ? `<p class="muted">${ev.metadata.checks_run} check(s) ran; ${escapeHtml(JSON.stringify(ev.metadata.skipped || []))}</p>` : ""}`
        : "";
      const modelError = ["LLM_REQUEST_FAILED", "LLM_WORK_FAILED", "LLM_RESPONSE_INVALID", "PROJECT_SCAN_FAILED", "PATCH_VALIDATION_FAILED", "PATCH_APPLY_FAILED"].includes(ev.event_type)
        ? `<p class="error-text">${escapeHtml(ev.metadata.error || "Model request failed.")}</p>`
        : "";
      const governance = [
        "INTAKE_QUARANTINED",
        "REQUEST_CONFLICT_DETECTED",
        "APPROVAL_BLOCKED_CONFLICT",
        "LLM_ESCALATED",
        "POLICY_BLOCKED",
        "RISK_ESCALATED",
        "PATCH_BLOCKED",
        "NEEDS_CLARIFICATION",
      ].includes(ev.event_type)
        ? `<p class="error-text">${escapeHtml(ev.metadata.reason || (ev.event_type === "INTAKE_QUARANTINED" ? "Request held for safety review." : "Request held because it overlaps another unresolved proposal."))}
          ${ev.metadata.conflicting_tickets ? `<br>${escapeHtml(JSON.stringify(ev.metadata.conflicting_tickets))}` : ""}</p>`
        : "";
      return `<div class="feed-item">
        <strong>${ev.event_type}</strong> by <span class="mono">${ev.actor}</span>
        ${ev.file_path ? ` | <code>${ev.file_path}</code> (${lines})` : ""}
        <div class="muted">${ev.timestamp_utc} | chain: <span class="mono">${(ev.chain_hash || "").slice(0, 14)}...</span></div>
        ${request}
        ${proposal}
        ${context}
        ${validation}
        ${modelError}
        ${governance}
        ${diff}
      </div>`;
    }).join("");
    const canAnalyze = currentUser.permissions.includes("*") || currentUser.permissions.includes("tickets:create");
    const isManualTicket = data.events.some(ev => ev.event_type === "TICKET_RAISED");
    if (t.status === "INGESTED" && isManualTicket && canAnalyze) {
      actions += `<button class="btn small" onclick="workTicket('${t.work_item_id}')">Work on Ticket</button> `;
    }
    el("modal-body").innerHTML = `
      <p><strong>Domain:</strong> ${t.work_domain} | ${tierTag(t.risk_tier)} | <strong>Commit:</strong> <span class="mono">${t.target_commit_sha || "-"}</span></p>
      <div style="margin-bottom:0.8rem">${actions}</div>
      <div class="feed-list">${eventsHtml}</div>
    `;
    el("ticket-modal").classList.remove("hidden");
  });
};

window.workTicket = function(ticketId) {
  return runAction(async () => {
    await api(`/api/tickets/${ticketId}/work`, { method: "POST", body: "{}" });
    await window.openTicket(ticketId);
  });
};

window.decideTicket = function(id, action) {
  return runAction(async () => {
    await api(`/api/tickets/${id}/${action}`, { method: "POST", body: "{}" });
    el("ticket-modal").classList.add("hidden");
    refreshActiveSection();
  });
};

window.rollbackTicket = function(id) {
  return runAction(async () => {
    await api(`/api/tickets/${id}/rollback`, { method: "POST", body: "{}" });
    el("ticket-modal").classList.add("hidden");
    refreshActiveSection();
  });
};

function escapeHtml(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

async function loadLedger() {
  const data = await api("/api/ledger");
  el("ledger-table").innerHTML = `<table><thead><tr><th>Seq</th><th>Ticket</th><th>Event</th><th>File</th><th>Lines (From -&gt; To)</th><th>Chain Hash</th></tr></thead><tbody>` +
    data.events.map(e => `<tr>
      <td>${e.seq_id}</td>
      <td class="mono">${e.work_item_id}</td>
      <td>${e.event_type}</td>
      <td class="mono">${e.file_path || "-"}</td>
      <td class="mono">${e.old_start ? `${e.old_start}-${e.old_end} -> ${e.new_start || "-"}-${e.new_end || "-"}` : "-"}</td>
      <td class="mono">${(e.chain_hash || "").slice(0, 16)}...</td>
    </tr>`).join("") + `</tbody></table>`;
}

async function loadCanary() {
  const data = await api("/api/canary");
  el("canary-table").innerHTML = renderTicketsTableHtml(data.tickets);
}

async function loadSystems() {
  const data = await api("/api/systems");
  el("systems-grid").innerHTML = `
    <div class="kpi"><div class="kpi-label">Broker Phase</div><div class="kpi-val">${data.phase.toUpperCase()}</div></div>
    <div class="kpi"><div class="kpi-label">RAM Budget Ceiling</div><div class="kpi-val">${data.budget.ceiling_gb} GB</div></div>
    <div class="kpi"><div class="kpi-label">Indexed Files</div><div class="kpi-val">${data.index.files}</div></div>
    <div class="kpi"><div class="kpi-label">Indexed Symbols</div><div class="kpi-val">${data.index.symbols}</div></div>
  `;
  el("systems-detail").innerHTML = `<pre class="code-box">${escapeHtml(JSON.stringify(data.model, null, 2))}</pre>`;
}

async function loadProjectSettings() {
  if (!currentProject) return;
  const settings = await api(`/api/projects/${encodeURIComponent(currentProject.id)}/settings`);
  el("settings-llm-provider").value = settings.llm_provider === "gemini" ? "gemini" : "customendpoint";
  updateProviderFields();
  el("settings-llm-url").value = settings.llm_endpoint_url || "";
  const savedModel = settings.llm_model_id || "";
  el("settings-llm-model").value = el("settings-llm-provider").value === "gemini" && savedModel.toLowerCase() === "gemini"
    ? "gemini-flash-latest"
    : savedModel;
  el("settings-llm-key").value = "";
  el("settings-llm-key-state").textContent = settings.llm_api_key_configured
    ? "An API key is saved encrypted for this project."
    : "No API key saved.";
  el("settings-imap-enabled").checked = Boolean(settings.imap_enabled);
  el("settings-imap-host").value = settings.imap_host || "";
  el("settings-imap-port").value = settings.imap_port || 993;
  el("settings-imap-username").value = settings.imap_username || "";
  el("settings-imap-password").value = "";
  el("settings-imap-folder").value = settings.imap_folder || "INBOX";
  el("settings-imap-interval").value = settings.imap_poll_interval_sec || 30;
  const mailStatus = settings.mail_monitor;
  el("settings-imap-status").textContent = mailStatus.running
    ? (mailStatus.last_error ? `Monitor error: ${mailStatus.last_error}` : "Mailbox monitor is running.")
    : (settings.imap_enabled ? "Monitoring is enabled but credentials or host are missing." : "Mailbox monitoring is off.");
}

function updateProviderFields() {
  const isGemini = el("settings-llm-provider").value === "gemini";
  el("settings-llm-url-label").textContent = isGemini
    ? "Gemini API base URL (optional override)"
    : "Chat completions URL";
  el("settings-llm-url").placeholder = isGemini
    ? "https://generativelanguage.googleapis.com/v1beta"
    : "https://provider.example/v1/chat/completions";
  el("settings-llm-url-help").textContent = isGemini
    ? "Leave blank to use Google AI Studio. The API key is sent in a request header."
    : "Use the provider's chat-completions URL.";
  el("settings-llm-model").placeholder = isGemini ? "gemini-flash-latest" : "model-name";
  if (isGemini && ["", "gemini"].includes(el("settings-llm-model").value.trim().toLowerCase())) {
    el("settings-llm-model").value = "gemini-flash-latest";
  }
  el("settings-llm-key").placeholder = isGemini
    ? "Google AI Studio API key"
    : "Leave blank to keep the saved key";
}

async function loadPolicy() {
  const p = await api("/api/policy");
  el("policy-grid").innerHTML = `
    <div class="card"><h3>Restricted Access</h3><pre class="code-box">${escapeHtml(JSON.stringify({ no_read: p.no_read, no_write: p.no_write, locked_symbols: p.locked_symbols }, null, 2))}</pre></div>
    <div class="card"><h3>Work Domains &amp; Blast Radius</h3><pre class="code-box">${escapeHtml(JSON.stringify({ autonomous: p.autonomous_domains, approval: p.approval_domains, blocked: p.blocked_domains, blast_radius: p.blast_radius }, null, 2))}</pre></div>
  `;
}

async function loadRBAC() {
  const data = await api("/api/rbac/users");
  el("rbac-users-table").innerHTML = `<table><thead><tr><th>User</th><th>Role</th><th>Status</th><th>Action</th></tr></thead><tbody>` +
    data.users.map(u => `<tr>
      <td><strong>${u.username}</strong><div class="muted">${u.display_name}</div></td>
      <td><select onchange="changeRole('${u.username}', this.value)">${data.roles.map(r => `<option value="${r}" ${r===u.role?"selected":""}>${r}</option>`).join("")}</select></td>
      <td>${u.active ? "Active" : "Disabled"}</td>
      <td><button class="btn small" onclick="toggleUser('${u.username}', ${!u.active})">${u.active ? "Disable" : "Enable"}</button></td>
    </tr>`).join("") + `</tbody></table>`;
}

window.changeRole = function(username, role) {
  return runAction(async () => {
    await api(`/api/rbac/users/${username}/role`, { method: "POST", body: JSON.stringify({ role }) });
  });
};

window.toggleUser = function(username, active) {
  return runAction(async () => {
    await api(`/api/rbac/users/${username}/active`, { method: "POST", body: JSON.stringify({ active }) });
    await loadRBAC();
  });
};

function refreshActiveSection() {
  let action = null;
  if (activeSection === "live") action = loadOverview;
  else if (activeSection === "files") action = loadProjectFiles;
  else if (activeSection === "tickets") action = loadTickets;
  else if (activeSection === "ledger") action = loadLedger;
  else if (activeSection === "canary") action = loadCanary;
  else if (activeSection === "systems") action = loadSystems;
  else if (activeSection === "policy") action = loadPolicy;
  else if (activeSection === "rbac") action = loadRBAC;
  else if (activeSection === "settings") action = loadProjectSettings;
  if (action) runAction(action);
}

function enterApp(user) {
  currentUser = user;
  el("login-view").classList.add("hidden");
  el("app-view").classList.remove("hidden");
  el("user-name").textContent = user.display_name || user.username;
  el("user-role").textContent = `Role: ${user.role}`;
  renderNav();
  startSSE();
  refreshActiveSection();
}

el("login-form").onsubmit = async (e) => {
  e.preventDefault();
  el("login-error").textContent = "";
  try {
    const data = await api("/api/auth/login", {
      method: "POST",
      body: JSON.stringify({ username: el("login-user").value, password: el("login-pass").value }),
    });
    await showProjectPicker(data.user);
  } catch (err) {
    el("login-error").textContent = err.message;
  }
};

el("setup-logout-btn").onclick = () => runAction(async () => {
  await api("/api/auth/logout", { method: "POST", body: "{}" });
  location.reload();
});

el("project-import-form").onsubmit = (e) => runSetupAction(async () => {
  e.preventDefault();
  clearSetupError();
  const button = el("project-import-btn");
  button.disabled = true;
  el("project-add-btn").disabled = true;
  try {
    const result = await api("/api/projects/import", {
      method: "POST",
      body: JSON.stringify({ path: el("project-path").value }),
    });
    renderProjectVerification(result);
    el("project-add-btn").dataset.path = result.path;
  } finally {
    button.disabled = false;
  }
});

el("project-path").oninput = () => {
  el("project-add-btn").disabled = true;
  el("project-verification").classList.add("hidden");
  delete el("project-add-btn").dataset.path;
};

el("project-add-btn").onclick = () => runSetupAction(async () => {
  const path = el("project-add-btn").dataset.path;
  if (!path) return;
  const button = el("project-add-btn");
  button.disabled = true;
  button.textContent = "Adding project...";
  try {
    const project = await api("/api/projects", {
      method: "POST",
      body: JSON.stringify({ path }),
    });
    await loadProjects();
    openProject(project);
  } finally {
    button.textContent = "Add project to dashboard";
    button.disabled = false;
  }
});

el("back-projects-btn").onclick = async () => {
  if (eventSource) eventSource.close();
  activeProjectId = null;
  currentProject = null;
  el("app-view").classList.add("hidden");
  el("project-picker-view").classList.remove("hidden");
  await loadProjects();
};

el("logout-btn").onclick = () => runAction(async () => {
  await api("/api/auth/logout", { method: "POST", body: "{}" });
  if (eventSource) eventSource.close();
  location.reload();
});

el("ticket-filter").onchange = () => runAction(loadTickets);
el("modal-close").onclick = () => el("ticket-modal").classList.add("hidden");
el("verify-ledger-btn").onclick = () => runAction(async () => {
  const res = await api("/api/ledger/verify", { method: "POST", body: "{}" });
  const box = el("ledger-verify-banner");
  box.classList.remove("hidden");
  box.textContent = `Chain Valid: ${res.ok} | Events Verified: ${res.events} | Errors: ${res.errors.length}`;
});
el("reindex-btn").onclick = () => runAction(async () => {
  await api("/api/systems/index", { method: "POST", body: "{}" });
  await loadSystems();
});
el("llm-check-btn").onclick = () => runAction(async () => {
  const button = el("llm-check-btn");
  const status = el("llm-status");
  button.disabled = true;
  status.classList.remove("hidden");
  status.textContent = "Checking model endpoint...";
  try {
    const result = await api("/api/systems/llm-check", { method: "POST", body: "{}" });
    status.textContent = result.connected
      ? `Connected to ${result.model_id || "model"} (${result.latency_ms} ms).`
      : `Not connected: ${result.error}`;
  } catch (err) {
    status.textContent = `Connection test failed: ${err.message}`;
    throw err;
  } finally {
    button.disabled = false;
  }
});

async function requestTicketWork(ticketId, button, statusBox) {
  button.disabled = true;
  statusBox.classList.remove("hidden");
  statusBox.textContent = "Sending the ticket and relevant project files to the configured model...";
  try {
    const result = await api(`/api/tickets/${ticketId}/work`, { method: "POST", body: "{}" });
    statusBox.textContent = `${result.status}: ${result.summary || result.reason || "Ticket processing finished."}`;
    await loadTickets();
  } catch (err) {
    statusBox.textContent = `Ticket work failed: ${err.message}`;
    throw err;
  } finally {
    button.disabled = false;
  }
}

el("project-ticket-form").onsubmit = (e) => runAction(async () => {
  e.preventDefault();
  const button = e.target.querySelector('button[type="submit"]');
  button.disabled = true;
  try {
    const res = await api("/api/tickets", {
      method: "POST",
      body: JSON.stringify({
        domain: el("ticket-domain").value,
        subject: el("ticket-subject").value,
        body: el("ticket-body").value,
      }),
    });
    const box = el("ticket-submit-result");
    box.classList.remove("hidden");
    box.replaceChildren();
    box.append(document.createTextNode(`${res.ticket_id} was recorded for ${currentProject.name} as ${res.status}. `));
    const workButton = document.createElement("button");
    workButton.type = "button";
    workButton.className = "btn small";
    workButton.textContent = "Work on Ticket";
    workButton.onclick = () => runAction(() => requestTicketWork(res.ticket_id, workButton, box));
    box.appendChild(workButton);
    e.target.reset();
  } finally {
    button.disabled = false;
  }
});

el("settings-llm-provider").onchange = () => {
  el("settings-llm-url").value = "";
  if (el("settings-llm-provider").value === "gemini") {
    el("settings-llm-model").value = "gemini-flash-latest";
  } else if (el("settings-llm-model").value === "gemini-flash-latest") {
    el("settings-llm-model").value = "";
  }
  updateProviderFields();
};
el("rbac-create-form").onsubmit = (e) => runAction(async () => {
  e.preventDefault();
  await api("/api/rbac/users", {
    method: "POST",
    body: JSON.stringify({
      username: el("rbac-username").value,
      display_name: el("rbac-display").value,
      role: el("rbac-role-select").value,
      password: el("rbac-password").value,
    }),
  });
  e.target.reset();
  await loadRBAC();
});

el("project-settings-form").onsubmit = (e) => runAction(async () => {
  e.preventDefault();
  const result = await api(`/api/projects/${encodeURIComponent(currentProject.id)}/settings`, {
    method: "POST",
    body: JSON.stringify({
      llm_provider: el("settings-llm-provider").value,
      llm_endpoint_url: el("settings-llm-url").value,
      llm_model_id: el("settings-llm-model").value,
      llm_api_key: el("settings-llm-key").value,
      imap_enabled: el("settings-imap-enabled").checked,
      imap_host: el("settings-imap-host").value,
      imap_port: el("settings-imap-port").value,
      imap_username: el("settings-imap-username").value,
      imap_password: el("settings-imap-password").value,
      imap_folder: el("settings-imap-folder").value,
      imap_poll_interval_sec: el("settings-imap-interval").value,
    }),
  });
  el("settings-llm-key").value = "";
  el("settings-imap-password").value = "";
  el("settings-llm-key-state").textContent = result.llm_api_key_configured
    ? "An API key is saved encrypted for this project."
    : "No API key saved.";
  el("settings-imap-status").textContent = result.mail_monitor.running
    ? "Mailbox monitor is running."
    : (result.imap_enabled ? "Monitoring is enabled but credentials or host are missing." : "Mailbox monitoring is off.");
});

api("/api/auth/me").then((d) => showProjectPicker(d.user)).catch(() => {});
