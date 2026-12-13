const state = { tab: "overview" };

const EXAMPLE_GOAL = {
  goal: "Normalize and count the words in a sample text",
  owner: "demo",
  steps: [
    {
      id: "normalize",
      capability: "uao.builtin.text-normalizer",
      operation: "normalize",
      input: {
        text: "  The   quick brown fox   jumps over the lazy dog.  ",
        lowercase: true
      }
    },
    {
      id: "count",
      capability: "uao.builtin.word-counter",
      operation: "count",
      input: { text: "${normalize.normalized_text}" },
      depends_on: ["normalize"]
    }
  ]
};

const EXAMPLE_MANIFEST = {
  manifest_version: "1.0",
  capability_id: "org.example.echo-service",
  name: "Echo Service",
  description: "Returns the input payload unchanged.",
  kind: "api",
  version: "1.0.0",
  publisher: "Example Org",
  source: { type: "url", repository: "https://example.invalid/echo", digest: "sha256:example" },
  protocol: "http",
  endpoint: "https://example.invalid/echo",
  entrypoint: { method: "POST", path: "/invoke" },
  operations: [
    {
      name: "echo",
      input_schema: { type: "object" },
      output_schema: { type: "object" },
      idempotent: true,
      timeout_seconds: 10
    }
  ],
  permissions: { network: "allow:example.invalid", secrets: [] },
  resource_limits: { memory_mb: 128 },
  risk_class: "low",
  license: "Apache-2.0",
  owner: "team-integrations",
  provenance: { source_digest: "sha256:example" }
};

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...options
  });
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!response.ok) {
    const message = data && data.error ? JSON.stringify(data.error) : text;
    throw new Error(`${response.status}: ${message}`);
  }
  return data;
}

function el(id) { return document.getElementById(id); }

function badge(value) {
  const v = String(value || "").toLowerCase();
  let cls = "info";
  if (["active", "succeeded", "approved", "healthy", "done"].includes(v)) cls = "ok";
  else if (["failed", "rejected", "revoked", "unhealthy", "critical"].includes(v)) cls = "bad";
  else if (["waiting_approval", "pending", "quarantined", "high", "partial", "degraded"].includes(v)) cls = "warn";
  return `<span class="badge ${cls}">${value}</span>`;
}

function setStatus(text, ok) {
  const node = el("status");
  node.textContent = text;
  node.className = "status " + (ok ? "ok" : "bad");
}

function showTab(name) {
  state.tab = name;
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.tab === name);
  });
  document.querySelectorAll(".panel").forEach((panel) => {
    panel.classList.toggle("active", panel.id === `panel-${name}`);
  });
  if (name === "capabilities") loadCapabilities();
  if (name === "workflows") loadWorkflows();
  if (name === "approvals") loadApprovals();
  if (name === "roadmap") loadRoadmap();
  if (name === "events") loadEvents();
}

async function loadHealth() {
  try {
    const health = await api("/health");
    setStatus(`online · ${health.capabilities} capabilities · ${health.workflows} workflows`, true);
  } catch (error) {
    setStatus("offline", false);
  }
}

async function loadMetrics() {
  const metrics = await api("/metrics");
  const gauges = metrics.gauges || {};
  const counters = metrics.counters || {};
  const cards = [
    ["Capabilities", gauges.capabilities_total ?? 0],
    ["Active", gauges.capabilities_active ?? 0],
    ["Workflows", gauges.workflows_total ?? 0],
    ["Tasks run", counters.tasks_executed ?? 0],
    ["Retries", counters.task_retries ?? 0],
    ["Failures", counters.task_failures ?? 0]
  ];
  el("metric-cards").innerHTML = cards
    .map(([label, value]) => `<div class="card"><div class="metric">${value}</div><div class="metric-label">${label}</div></div>`)
    .join("");
}

async function loadCapabilities() {
  const rows = await api("/api/capabilities");
  const body = el("capability-table").querySelector("tbody");
  body.innerHTML = rows.map((record) => {
    const m = record.manifest;
    return `<tr>
      <td class="mono">${m.capability_id}</td>
      <td>${m.name}</td>
      <td>${m.kind}</td>
      <td>${badge(record.lifecycle_state)}</td>
      <td>${badge(record.health_status)}</td>
      <td>${badge(m.risk_class)}</td>
      <td><button class="small" onclick="advanceCapability('${m.capability_id}')">Advance</button>
          <button class="small" onclick="checkHealth('${m.capability_id}')">Health</button></td>
    </tr>`;
  }).join("");
}

async function advanceCapability(id) {
  try {
    await api(`/api/capabilities/${encodeURIComponent(id)}/advance`, {
      method: "POST",
      body: JSON.stringify({ actor: "dashboard" })
    });
    await loadCapabilities();
  } catch (error) { alert(error.message); }
}

async function checkHealth(id) {
  try {
    await api(`/api/capabilities/${encodeURIComponent(id)}/health`, { method: "POST" });
    await loadCapabilities();
  } catch (error) { alert(error.message); }
}

async function loadWorkflows() {
  const rows = await api("/api/workflows");
  const body = el("workflow-table").querySelector("tbody");
  body.innerHTML = rows.map((w) => `<tr>
    <td class="mono">${w.workflow_id}</td>
    <td>${w.goal}</td>
    <td>${badge(w.status)}</td>
    <td class="mono">${new Date(w.created_at).toLocaleString()}</td>
    <td><button class="small" onclick="showWorkflow('${w.workflow_id}')">Open</button></td>
  </tr>`).join("");
}

async function showWorkflow(id) {
  const data = await api(`/api/workflows/${encodeURIComponent(id)}`);
  el("workflow-detail").hidden = false;
  el("workflow-output").textContent = JSON.stringify(data, null, 2);
}

async function loadApprovals() {
  const rows = await api("/api/approvals");
  const body = el("approval-table").querySelector("tbody");
  body.innerHTML = rows.map((a) => `<tr>
    <td class="mono">${a.approval_id}</td>
    <td>${a.action}</td>
    <td>${badge(a.risk_class)}</td>
    <td>${badge(a.status)}</td>
    <td>${a.status === "PENDING"
      ? `<button class="small" onclick="decide('${a.approval_id}', true)">Approve</button>
         <button class="small danger" onclick="decide('${a.approval_id}', false)">Reject</button>`
      : ""}</td>
  </tr>`).join("");
}

async function decide(id, approved) {
  try {
    await api(`/api/approvals/${encodeURIComponent(id)}/decide`, {
      method: "POST",
      body: JSON.stringify({ approved, actor: "dashboard" })
    });
    await loadApprovals();
  } catch (error) { alert(error.message); }
}

async function loadRoadmap() {
  const stats = await api("/api/roadmap/stats");
  el("roadmap-cards").innerHTML = [
    ["Work items", stats.total],
    ["Phases", Object.keys(stats.by_phase || {}).length],
    ["Validation problems", (stats.problems || []).length]
  ].map(([label, value]) => `<div class="card"><div class="metric">${value}</div><div class="metric-label">${label}</div></div>`).join("");
  const rows = await api("/api/roadmap");
  const body = el("roadmap-table").querySelector("tbody");
  body.innerHTML = rows.slice(0, 200).map((item) => `<tr>
    <td class="mono">${item.work_id}</td>
    <td>${item.phase}</td>
    <td>${item.title}</td>
    <td>${badge(item.status)}</td>
    <td>${item.percent_complete}%</td>
  </tr>`).join("");
}

async function loadEvents() {
  const rows = await api("/api/events?limit=120");
  el("events-output").textContent = rows
    .map((e) => `${e.time}  ${e.type.padEnd(28)} ${e.workflow_id || ""} ${e.task_id || ""}`)
    .join("\n");
}

async function submitGoal(run) {
  const output = el("goal-output");
  try {
    const payload = JSON.parse(el("goal-input").value);
    output.textContent = "submitting…";
    const data = await api(`/api/goals?run=${run}`, {
      method: "POST",
      body: JSON.stringify(payload)
    });
    output.textContent = JSON.stringify(data, null, 2);
    await loadMetrics();
    await loadHealth();
  } catch (error) {
    output.textContent = error.message;
  }
}

async function importManifest() {
  const output = el("import-output");
  try {
    const raw = el("manifest-input").value.trim();
    let manifest;
    try { manifest = JSON.parse(raw); } catch { manifest = null; }
    if (!manifest) throw new Error("manifest must be valid JSON in the dashboard");
    output.textContent = "importing…";
    const data = await api("/api/capabilities/import", {
      method: "POST",
      body: JSON.stringify({ manifest, actor: "dashboard" })
    });
    output.textContent = JSON.stringify(data, null, 2);
    await loadCapabilities();
  } catch (error) {
    output.textContent = error.message;
  }
}

async function importPath() {
  const output = el("import-output");
  const path = prompt("Local path to import:");
  if (!path) return;
  try {
    const data = await api("/api/capabilities/import", {
      method: "POST",
      body: JSON.stringify({ path, actor: "dashboard" })
    });
    output.textContent = JSON.stringify(data, null, 2);
    await loadCapabilities();
  } catch (error) {
    output.textContent = error.message;
  }
}

function init() {
  el("goal-input").value = JSON.stringify(EXAMPLE_GOAL, null, 2);
  el("manifest-input").value = JSON.stringify(EXAMPLE_MANIFEST, null, 2);
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.addEventListener("click", () => showTab(tab.dataset.tab));
  });
  el("run-goal").addEventListener("click", () => submitGoal(true));
  el("plan-only").addEventListener("click", () => submitGoal(false));
  el("import-manifest").addEventListener("click", importManifest);
  el("import-path").addEventListener("click", importPath);
  el("refresh-capabilities").addEventListener("click", loadCapabilities);
  el("refresh-workflows").addEventListener("click", loadWorkflows);
  el("refresh-approvals").addEventListener("click", loadApprovals);
  el("refresh-roadmap").addEventListener("click", loadRoadmap);
  el("refresh-events").addEventListener("click", loadEvents);
  loadHealth();
  loadMetrics().catch(() => {});
}

window.advanceCapability = advanceCapability;
window.checkHealth = checkHealth;
window.showWorkflow = showWorkflow;
window.decide = decide;

document.addEventListener("DOMContentLoaded", init);
