// UAO admin console (UAO-P09-101, ADR-0031). Plain ES module, no build step, no third-party code.
// Every value from the API is rendered with textContent / DOM nodes, never as HTML.
// The console holds no authority of its own: every action is an API call checked by the control plane.

// API surface used by the console. tests/distributed/test_admin_console.py checks that each entry
// is a real route of the control-plane app with the same method.
export const ROUTES = {
  whoami: ["GET", "/v1/whoami"],
  health: ["GET", "/v1/health"],
  ready: ["GET", "/v1/ready"],
  cluster: ["GET", "/v1/cluster"],
  tenants: ["GET", "/v1/admin/tenants"],
  createTenant: ["POST", "/v1/admin/tenants"],
  setQuotas: ["PUT", "/v1/admin/tenants/{tenant_id}/quotas"],
  tenantUsage: ["GET", "/v1/admin/tenants/{tenant_id}/usage"],
  enrollmentToken: ["POST", "/v1/admin/enrollment-tokens"],
  nodes: ["GET", "/v1/nodes"],
  nodeHistory: ["GET", "/v1/nodes/{node_id}/history"],
  nodeAction: ["POST", "/v1/nodes/{node_id}/{action}"],
  workflows: ["GET", "/v1/workflows"],
  submitWorkflow: ["POST", "/v1/workflows"],
  workflow: ["GET", "/v1/workflows/{workflow_id}"],
  workflowEvents: ["GET", "/v1/workflows/{workflow_id}/events"],
  workflowCommand: ["POST", "/v1/workflows/{workflow_id}/commands"],
  approvals: ["GET", "/v1/approvals"],
  decide: ["POST", "/v1/approvals/{approval_id}/decide"],
  domainSchema: ["GET", "/v1/domain/schema"],
  entities: ["GET", "/v1/domain/entities"],
  upsertEntity: ["POST", "/v1/domain/entities"],
  entity: ["GET", "/v1/domain/entities/{ref}"],
  entityHistory: ["GET", "/v1/domain/entities/{ref}/history"],
  entityTransition: ["POST", "/v1/domain/entities/{ref}/transition"],
  link: ["POST", "/v1/domain/relations"],
  humanTasks: ["GET", "/v1/human-tasks"],
  myHumanTasks: ["GET", "/v1/human-tasks/mine"],
  humanTaskAction: ["POST", "/v1/human-tasks/{htask_id}/{action}"],
  audit: ["GET", "/v1/audit"],
  auditVerify: ["GET", "/v1/audit/verify"],
  dlq: ["GET", "/v1/dlq"],
  dlqReplay: ["POST", "/v1/dlq/{dl_id}/replay"],
};

const TOKEN_KEY = "uao.admin.token";
const state = { me: null };

// ------------------------------------------------------------------ API client
export class ApiError extends Error {
  constructor(status, body) {
    const err = (body && body.error) || {};
    super(`${status} ${err.code || ""} ${err.message || (typeof body === "string" ? body : "")}`.trim());
    this.status = status;
    this.body = body;
  }
}

function path(name, params = {}, query = {}) {
  const [method, template] = ROUTES[name];
  const p = template.replace(/\{(\w+)\}/g, (_, k) => {
    if (params[k] === undefined || params[k] === null || params[k] === "") throw new Error(`missing ${k}`);
    // entity refs ("Type:key") travel as a path; every other parameter is one segment
    return k === "ref" ? String(params[k]).split("/").map(encodeURIComponent).join("/")
      : encodeURIComponent(String(params[k]));
  });
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) if (v !== undefined && v !== null && v !== "") qs.set(k, String(v));
  return [method, qs.toString() ? `${p}?${qs}` : p];
}

async function call(name, { params, query, body } = {}) {
  const [method, url] = path(name, params, query);
  const headers = { Accept: "application/json" };
  const token = sessionStorage.getItem(TOKEN_KEY);
  if (token) headers.Authorization = `Bearer ${token}`;
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const resp = await fetch(url, { method, headers, body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "omit", cache: "no-store", redirect: "error" });
  const text = await resp.text();
  let data = text;
  try { data = text ? JSON.parse(text) : null; } catch { /* plain text */ }
  if (!resp.ok) {
    if (resp.status === 401) signOut("Session rejected by the API (401). Sign in again.");
    throw new ApiError(resp.status, data);
  }
  return data;
}

// ------------------------------------------------------------------ DOM helpers (text only)
function h(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "on") for (const [ev, fn] of Object.entries(v)) node.addEventListener(ev, fn);
    else if (k === "class") node.className = v;
    else if (k === "dataset") Object.assign(node.dataset, v);
    else if (k in node && typeof v !== "string") node[k] = v;
    else node.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children.flat(Infinity)) {
    if (c === undefined || c === null || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

// CSSOM assignment, not a style attribute: the CSP has no 'unsafe-inline' for styles
function bar(pct) {
  const span = document.createElement("span");
  span.style.width = `${pct}%`;
  return span;
}

const fmtTime = (t) => (t ? new Date(Number(t) * 1000).toISOString().replace("T", " ").slice(0, 19) : "");
const json = (v) => h("pre", {}, JSON.stringify(v, null, 2));
const card = (title, ...body) => h("section", { class: "card" }, h("h2", {}, title), ...body);

function pill(text) {
  const t = String(text ?? "");
  const cls = /^(SUCCEEDED|APPROVED|ACTIVE|COMPLETED|healthy|ok|true)$/i.test(t) ? "ok"
    : /^(FAILED|REJECTED|CANCELED|EXPIRED|LOST|DEREGISTERED|false)$/i.test(t) ? "bad"
      : /^(PENDING|RUNNING|DRAINING|COMPENSATING|PAUSED|OFFERED|ACCEPTED)$/i.test(t) ? "warn" : "";
  return h("span", { class: `pill ${cls}` }, t);
}

function table(rows, columns, { onRow, testid } = {}) {
  if (!rows || !rows.length) return h("p", { class: "muted", "data-testid": testid }, "Nothing to show.");
  return h("div", { class: "table-wrap" }, h("table", { "data-testid": testid },
    h("thead", {}, h("tr", {}, columns.map((c) => h("th", {}, c.label)))),
    h("tbody", {}, rows.map((r) => h("tr", { class: onRow ? "clickable" : "", on: onRow ? { click: () => onRow(r) } : {} },
      columns.map((c) => h("td", {}, c.render ? c.render(r) : String(r[c.key] ?? "")))))),
  ));
}

function notify(text, error = false) {
  const box = document.getElementById("status");
  const msg = h("div", { class: `msg${error ? " error" : ""}`, "data-testid": error ? "error" : "notice" }, text);
  box.append(msg);
  while (box.children.length > 4) box.firstElementChild.remove();
  msg.addEventListener("click", () => msg.remove());
  setTimeout(() => msg.remove(), error ? 12000 : 5000);
}

// Run an action; API errors are shown, never swallowed.
async function act(fn, done) {
  try {
    const out = await fn();
    if (done) notify(typeof done === "function" ? done(out) : done);
    return out;
  } catch (exc) {
    notify(exc.message || String(exc), true);
    return undefined;
  }
}

function parseJson(text, what) {
  try { return JSON.parse(text); } catch (exc) { throw new Error(`${what}: invalid JSON (${exc.message})`); }
}

const view = () => document.getElementById("view");
const isPlatformAdmin = () => state.me && state.me.tenant_id === "*" && state.me.roles.includes("admin");

// ------------------------------------------------------------------ views
const VIEWS = {
  async overview(root) {
    const [health, ready] = await Promise.all([call("health"), call("ready").catch((e) => e.body)]);
    root.append(h("div", { class: "grid" },
      card("Principal", h("dl", { class: "kv", "data-testid": "whoami" },
        h("dt", {}, "principal"), h("dd", {}, state.me.principal_id),
        h("dt", {}, "tenant"), h("dd", {}, state.me.tenant_id),
        h("dt", {}, "kind"), h("dd", {}, state.me.kind),
        h("dt", {}, "roles"), h("dd", {}, state.me.roles.join(", ") || "(none)"))),
      card("Replica", h("dl", { class: "kv" },
        h("dt", {}, "health"), h("dd", {}, pill(health.status)),
        h("dt", {}, "ready"), h("dd", {}, pill(String(ready && ready.ready))),
        h("dt", {}, "replica"), h("dd", {}, health.replica_id)))));
    const cluster = await call("cluster").catch((e) => e);
    if (cluster instanceof Error) {
      root.append(card("Cluster", h("p", { class: "muted", "data-testid": "cluster-denied" }, cluster.message)));
      return;
    }
    root.append(h("div", { class: "grid" },
      card("Replicas", table(cluster.replicas, [
        { label: "replica", key: "replica_id" }, { label: "alive", render: (r) => pill(String(r.alive)) },
        { label: "partitions owned", key: "owned" }, { label: "last seen", render: (r) => fmtTime(r.last_seen) }],
      { testid: "replicas" })),
      card("Dispatch queue", table(Object.entries(cluster.queue).map(([k, v]) => ({ state: k, n: v })),
        [{ label: "state", key: "state" }, { label: "tasks", key: "n" }], { testid: "queue" }))));
  },

  async tenants(root) {
    const tenants = await call("tenants");
    const detail = h("div", { "data-testid": "tenant-detail" });
    const showTenant = async (t) => {
      detail.replaceChildren(h("p", { class: "muted" }, "Loading…"));
      const usage = await act(() => call("tenantUsage", { params: { tenant_id: t.tenant_id } }));
      if (!usage) { detail.replaceChildren(); return; }
      const q = usage.quotas || {};
      const meter = (label, used, limit, testid) => {
        const pct = limit ? Math.min(100, (100 * used) / limit) : 0;
        return h("div", { "data-testid": testid },
          h("label", {}, `${label}: ${used}${limit !== undefined && limit !== null ? ` / ${limit}` : " (no limit)"}`),
          h("div", { class: `meter${pct >= 90 ? " high" : ""}` }, bar(pct)));
      };
      const quotaBox = h("textarea", { "data-testid": "quota-json", "aria-label": "Quotas JSON" },
        JSON.stringify(q, null, 2));
      detail.replaceChildren(card(`Tenant ${t.tenant_id}`,
        (usage.scope && usage.scope.site_restricted)
          ? h("p", { class: "muted", "data-testid": "usage-scope" }, "Counts and costs cover only the sites you may read.")
          : null,
        meter("Active workflows", usage.workflows.active, q.max_active_workflows, "meter-active"),
        meter("Committed active cost (budget.max_cost)", usage.cost.committed_active, q.max_active_cost,
          "meter-cost"),
        h("dl", { class: "kv" },
          h("dt", {}, "cost consumed (active)"), h("dd", { "data-testid": "cost-active" }, usage.cost.consumed_active),
          h("dt", {}, "cost consumed (all)"), h("dd", { "data-testid": "cost-total" }, usage.cost.consumed_total),
          h("dt", {}, "malformed usage records (excluded)"),
          h("dd", { "data-testid": "cost-malformed" }, usage.cost.malformed_usage_records ?? 0),
          h("dt", {}, "per-workflow cost cap"), h("dd", {}, q.max_cost_per_workflow ?? "(none)"),
          h("dt", {}, "workflows by status"), h("dd", {},
            Object.entries(usage.workflows.by_status).map(([k, v]) => `${k}: ${v}`).join(", ") || "(none)")),
        h("label", {}, "Quotas (replaces the tenant's quota object; validated by the API)"), quotaBox,
        h("button", { type: "button", "data-testid": "save-quotas", on: { click: () => act(async () => {
          await call("setQuotas", { params: { tenant_id: t.tenant_id }, body: parseJson(quotaBox.value, "quotas") });
          await showTenant(t);
        }, "Quotas saved") } }, "Save quotas")));
    };
    root.append(card("Tenants", table(tenants, [
      { label: "tenant", key: "tenant_id" }, { label: "name", key: "name" },
      { label: "quotas", render: (r) => Object.keys(r.quotas || {}).length ? JSON.stringify(r.quotas) : "(none)" },
      { label: "created", render: (r) => fmtTime(r.created_at) }], { onRow: showTenant, testid: "tenants" })), detail);
    if (isPlatformAdmin()) {
      const id = h("input", { "data-testid": "new-tenant-id", "aria-label": "Tenant id" });
      const name = h("input", { "data-testid": "new-tenant-name", "aria-label": "Tenant name" });
      root.append(card("Create tenant", h("div", { class: "row" },
        h("div", {}, h("label", {}, "Tenant id"), id), h("div", {}, h("label", {}, "Name"), name),
        h("button", { type: "button", "data-testid": "create-tenant", on: { click: () => act(async () => {
          await call("createTenant", { body: { tenant_id: id.value.trim(), name: name.value.trim() } });
          await render();
        }, "Tenant created") } }, "Create"))));
    }
    if (tenants.length === 1) await showTenant(tenants[0]);
  },

  async nodes(root) {
    const nodes = await call("nodes");
    const detail = h("div", { "data-testid": "node-detail" });
    const showNode = async (n) => {
      const hist = await act(() => call("nodeHistory", { params: { node_id: n.node_id } }));
      const reason = h("input", { "data-testid": "node-reason", "aria-label": "Reason", placeholder: "reason (audited)" });
      const action = (a, cls) => h("button", { type: "button", class: cls, "data-testid": `node-${a}`,
        on: { click: () => act(async () => {
          await call("nodeAction", { params: { node_id: n.node_id, action: a }, body: { reason: reason.value } });
          await render();
        }, `Node ${a} requested`) } }, a);
      detail.replaceChildren(card(`Node ${n.name || n.node_id}`, json(n),
        h("div", { class: "row" }, reason, action("drain", "secondary"), action("undrain", "secondary"),
          action("deregister", "danger")),
        h("h2", {}, "History"), table(hist || [], [
          { label: "time", render: (r) => fmtTime(r.at) }, { label: "event", key: "type" },
          { label: "actor", key: "actor" }, { label: "detail", key: "detail_json" }])));
    };
    root.append(card("Nodes", table(nodes, [
      { label: "node", key: "node_id" }, { label: "name", key: "name" }, { label: "tenant", key: "tenant_id" },
      { label: "pool", key: "pool" }, { label: "site", key: "site" }, { label: "status", render: (r) => pill(r.status) },
      { label: "leases", key: "active_leases" }, { label: "last heartbeat", render: (r) => fmtTime(r.last_heartbeat) }],
    { onRow: showNode, testid: "nodes" })), detail);
    if (state.me.roles.includes("admin")) {
      const pool = h("input", { value: "default", "aria-label": "Pool" });
      const site = h("input", { value: "*", "aria-label": "Site" });
      const out = h("div", { "data-testid": "enrollment-out" });
      root.append(card("Enrol a node", h("p", { class: "muted" },
        "Creates a single-use enrolment token. It is shown once; hand it to the node operator."),
      h("div", { class: "row" }, h("div", {}, h("label", {}, "Pool"), pool), h("div", {}, h("label", {}, "Site"), site),
        h("button", { type: "button", "data-testid": "create-enrollment", on: { click: () => act(async () => {
          const res = await call("enrollmentToken", { body: { pool: pool.value, site: site.value } });
          out.replaceChildren(h("label", {}, "Enrolment token"), h("pre", {}, res.enrollment_token));
        }, "Enrolment token created") } }, "Create token")), out));
    }
  },

  async workflows(root) {
    const status = h("select", { "aria-label": "Status filter", "data-testid": "wf-status" },
      ["", "RUNNING", "SUCCEEDED", "FAILED", "CANCELED", "COMPENSATED", "COMPENSATING"].map((s) =>
        h("option", { value: s }, s || "any status")));
    status.value = sessionStorage.getItem("uao.admin.wfstatus") || "";
    const listBox = h("div");
    const detail = h("div", { "data-testid": "wf-detail" });
    const showWf = async (w) => {
      const wf = await act(() => call("workflow", { params: { workflow_id: w.workflow_id } }));
      if (!wf) return;
      const events = await act(() => call("workflowEvents", { params: { workflow_id: w.workflow_id } })) || [];
      const cmd = (kind, cls) => h("button", { type: "button", class: cls, "data-testid": `wf-${kind}`,
        on: { click: () => act(async () => {
          await call("workflowCommand", { params: { workflow_id: wf.workflow_id }, body: { kind } });
          await showWf(w);
        }, `${kind} accepted`) } }, kind);
      detail.replaceChildren(card(`Plan ${wf.workflow_id}`,
        h("dl", { class: "kv" },
          h("dt", {}, "goal"), h("dd", {}, wf.goal),
          h("dt", {}, "status"), h("dd", { "data-testid": "wf-detail-status" }, pill(wf.status), wf.paused ? " (paused)" : ""),
          h("dt", {}, "tenant"), h("dd", {}, wf.tenant_id),
          h("dt", {}, "owner"), h("dd", {}, wf.owner),
          h("dt", {}, "budget"), h("dd", {}, JSON.stringify(wf.budget)),
          h("dt", {}, "usage"), h("dd", { "data-testid": "wf-usage" }, JSON.stringify(wf.usage)),
          h("dt", {}, "trace"), h("dd", {}, wf.trace_id)),
        h("div", { class: "row" }, cmd("pause", "secondary"), cmd("resume", "secondary"), cmd("cancel", "danger"),
          h("button", { type: "button", class: "secondary", "data-testid": "wf-refresh", on: { click: () => act(async () => {
            await load();
            await showWf(w);
          }) } }, "Refresh")),
        h("h2", {}, "Tasks"), table(wf.tasks, [
          { label: "step", key: "step_id" }, { label: "capability", key: "capability_id" },
          { label: "operation", key: "operation" }, { label: "status", render: (t) => pill(t.status) },
          { label: "attempt", render: (t) => `${t.attempt}/${t.max_attempts}` },
          { label: "depends on", render: (t) => (t.depends_on || []).join(", ") },
          { label: "output / error", render: (t) => JSON.stringify(t.error || t.output || "") }], { testid: "wf-tasks" }),
        h("h2", {}, "Events"), table(events.slice(-200), [
          { label: "#", key: "seq" }, { label: "time", render: (e) => fmtTime(e.time) }, { label: "type", key: "type" },
          { label: "task", key: "task_id" }, { label: "actor", key: "actor" }])));
    };
    const load = async () => {
      sessionStorage.setItem("uao.admin.wfstatus", status.value);
      const rows = await call("workflows", { query: { status: status.value, limit: 200 } });
      listBox.replaceChildren(table(rows, [
        { label: "plan", key: "workflow_id" }, { label: "goal", key: "goal" }, { label: "tenant", key: "tenant_id" },
        { label: "status", render: (r) => pill(r.paused ? "PAUSED" : r.status) },
        { label: "created", render: (r) => fmtTime(r.created_at) }], { onRow: showWf, testid: "workflows" }));
    };
    status.addEventListener("change", () => act(load));
    const goal = h("textarea", { "data-testid": "wf-json", "aria-label": "Workflow JSON" }, JSON.stringify({
      goal: "Uppercase a greeting", steps: [{ id: "up", capability: "uao.builtin.uppercase", operation: "transform",
        input: { text: "hello" } }] }, null, 2));
    root.append(card("Plans", h("div", { class: "row" }, status,
      h("button", { type: "button", class: "secondary", on: { click: () => act(load) } }, "Reload")), listBox), detail,
    card("Submit a plan", h("p", { class: "muted" }, "Body of POST /v1/workflows: goal, steps, optional budget and deadline."),
      goal, h("button", { type: "button", "data-testid": "wf-submit", on: { click: () => act(async () => {
        const res = await call("submitWorkflow", { body: parseJson(goal.value, "workflow") });
        await load();
        await showWf(res);
        return res;
      }, (res) => `Submitted ${res.workflow_id}`) } }, "Submit")));
    await load();
  },

  async approvals(root) {
    const status = h("select", { "aria-label": "Approval status", "data-testid": "apr-status" },
      ["PENDING", "APPROVED", "REJECTED", "EXPIRED"].map((s) => h("option", { value: s }, s)));
    const box = h("div");
    const load = async () => {
      const rows = await call("approvals", { query: { status: status.value } });
      box.replaceChildren(...(rows.length ? rows.map((a) => {
        const note = h("input", { "aria-label": "Note", placeholder: "note (audited)", "data-testid": "apr-note" });
        const decide = (decision, cls) => h("button", { type: "button", class: cls, "data-testid": `apr-${decision}`,
          on: { click: () => act(async () => {
            // scope_hash binds the decision to exactly what is displayed (ADR-0027)
            await call("decide", { params: { approval_id: a.approval_id },
              body: { decision, scope_hash: a.scope_hash, note: note.value } });
            await load();
          }, `Decision recorded: ${decision}`) } }, decision);
        return card(`Approval ${a.approval_id}`, h("dl", { class: "kv", "data-testid": "approval" },
          h("dt", {}, "status"), h("dd", {}, pill(a.status)),
          h("dt", {}, "kind"), h("dd", {}, a.kind),
          h("dt", {}, "plan"), h("dd", {}, a.workflow_id),
          h("dt", {}, "requested by"), h("dd", {}, a.requested_by),
          h("dt", {}, "approver roles"), h("dd", {}, (a.approver_roles || []).join(", ")),
          h("dt", {}, "required"), h("dd", {}, `${(a.decisions || []).filter((d) => d.decision === "approve").length} / ${a.required_count}`),
          h("dt", {}, "scope hash"), h("dd", {}, a.scope_hash),
          h("dt", {}, "expires"), h("dd", {}, fmtTime(a.expires_at))),
        h("label", {}, "Action under approval"), json({ resources: a.resources, context: a.context }),
        a.status === "PENDING" ? h("div", { class: "row" }, note, decide("approve"), decide("reject", "danger")) : null,
        (a.decisions || []).length ? json(a.decisions) : null);
      }) : [h("p", { class: "muted", "data-testid": "approval-empty" }, "No approvals with this status.")]));
    };
    status.addEventListener("change", () => act(load));
    root.append(card("Approvals", h("div", { class: "row" }, status,
      h("button", { type: "button", class: "secondary", "data-testid": "apr-reload", on: { click: () => act(load) } }, "Reload"))),
    box);
    await load();
  },

  async domain(root) {
    const schema = await call("domainSchema");
    // platform principals ("*") have no own domain data: they pick the tenant they act in
    const platform = state.me.tenant_id === "*";
    const tenantIn = h("input", { "aria-label": "Tenant", "data-testid": "dom-tenant", placeholder: "tenant id",
      value: sessionStorage.getItem("uao.admin.domtenant") || "" });
    const tq = () => (platform ? { tenant_id: tenantIn.value.trim() } : {});
    const types = Object.keys(schema.entity_types).sort();
    const typeSel = h("select", { "aria-label": "Entity type", "data-testid": "dom-type" },
      h("option", { value: "" }, "all types"), types.map((t) => h("option", { value: t }, t)));
    const list = h("div");
    const detail = h("div", { "data-testid": "dom-detail" });
    const showEntity = async (e) => {
      const ref = e.ref || `${e.type}:${e.key}`;
      const [full, hist] = await Promise.all([act(() => call("entity", { params: { ref }, query: tq() })),
        act(() => call("entityHistory", { params: { ref }, query: tq() }))]);
      if (!full) return;
      const ent = full.entity || full;
      const states = (schema.entity_types[ent.type] || {}).states;
      const current = ent.attrs && ent.attrs.state;
      const next = states ? (states[current] || Object.keys(states)) : [];
      const target = h("select", { "aria-label": "Target state", "data-testid": "dom-target" },
        next.map((s) => h("option", { value: s }, s)));
      detail.replaceChildren(card(`${ent.type} ${ent.key}`,
        h("dl", { class: "kv" },
          h("dt", {}, "name"), h("dd", { "data-testid": "dom-name" }, ent.name),
          h("dt", {}, "state"), h("dd", { "data-testid": "dom-state" }, current ?? "(none)"),
          h("dt", {}, "version"), h("dd", {}, ent.version),
          h("dt", {}, "updated"), h("dd", {}, `${fmtTime(ent.updated_at)} by ${ent.updated_by}`)),
        states ? h("div", { class: "row" }, target, h("button", { type: "button", "data-testid": "dom-transition",
          on: { click: () => act(async () => {
            await call("entityTransition", { params: { ref }, body: { state: target.value, if_version: ent.version, ...tq() } });
            await showEntity(ent);
          }, "State changed") } }, "Change state")) : null,
        h("label", {}, "Entity, relations and children"), json(full),
        h("h2", {}, "History"), table(hist || [], [
          { label: "version", key: "version" }, { label: "time", render: (r) => fmtTime(r.at) },
          { label: "change", key: "change" }, { label: "by", key: "actor" }], { testid: "dom-history" })));
    };
    const load = async () => {
      if (platform && !tenantIn.value.trim()) {
        list.replaceChildren(h("p", { class: "muted" }, "Enter the tenant to work in."));
        return;
      }
      sessionStorage.setItem("uao.admin.domtenant", tenantIn.value.trim());
      const rows = await call("entities", { query: { type: typeSel.value, limit: 500, ...tq() } });
      list.replaceChildren(table(rows, [
        { label: "ref", key: "ref" }, { label: "name", key: "name" },
        { label: "state", render: (r) => (r.attrs && r.attrs.state) || "" },
        { label: "version", key: "version" }, { label: "updated", render: (r) => fmtTime(r.updated_at) }],
      { onRow: showEntity, testid: "entities" }));
    };
    typeSel.addEventListener("change", () => act(load));
    const spec = h("textarea", { "data-testid": "dom-json", "aria-label": "Entity JSON" }, JSON.stringify(
      { type: "Site", key: "plant-1", name: "Plant 1", parent: null, attrs: { kind: "plant" } }, null, 2));
    const rel = h("textarea", { "data-testid": "rel-json", "aria-label": "Relation JSON" }, JSON.stringify(
      { type: "member_of", src: "Person:p1", dst: "Team:t1" }, null, 2));
    root.append(card("Enterprise model", h("p", { class: "muted" },
      `${types.length} entity types, ${Object.keys(schema.relation_types).length} relation types (ADR-0017).`),
    h("div", { class: "row" }, platform ? tenantIn : null, typeSel,
      h("button", { type: "button", class: "secondary", "data-testid": "dom-reload", on: { click: () => act(load) } },
        "Reload")), list), detail,
    h("div", { class: "grid" },
      card("Create or update an entity", spec, h("button", { type: "button", "data-testid": "dom-save",
        on: { click: () => act(async () => {
          const res = await call("upsertEntity", { body: { ...tq(), ...parseJson(spec.value, "entity") } });
          await load();
          await showEntity(res.entity || res);
        }, "Entity saved") } }, "Save")),
      card("Link two entities", rel, h("button", { type: "button", "data-testid": "rel-save",
        on: { click: () => act(() => call("link", { body: { ...tq(), ...parseJson(rel.value, "relation") } }),
          "Relation saved") } },
      "Link"))));
    await load();
  },

  async humantasks(root) {
    const box = h("div");
    const scope = h("select", { "aria-label": "Scope", "data-testid": "ht-scope" },
      h("option", { value: "mine" }, "assigned to me"), h("option", { value: "all" }, "all (supervisor)"));
    const load = async () => {
      const rows = scope.value === "mine" ? await call("myHumanTasks") : await call("humanTasks");
      box.replaceChildren(table(rows, [
        { label: "task", key: "htask_id" }, { label: "title", key: "title" },
        { label: "state", render: (r) => pill(r.state) }, { label: "assigned to", key: "assigned_to" },
        { label: "actions", render: (r) => h("span", {}, ["accept", "refuse", "complete"].map((a) =>
          h("button", { type: "button", class: "secondary", "data-testid": `ht-${a}`, on: { click: (ev) => {
            ev.stopPropagation();
            act(async () => {
              const body = a === "refuse" ? { reason: prompt("Reason for refusing") || "" }
                : a === "complete" ? { output: {}, note: "completed in admin console" } : { if_version: r.row_version };
              await call("humanTaskAction", { params: { htask_id: r.htask_id, action: a }, body });
              await load();
            }, `Task ${a}ed`);
          } } }, a))) }], { testid: "human-tasks" }));
    };
    scope.addEventListener("change", () => act(load));
    root.append(card("Human tasks", h("div", { class: "row" }, scope,
      h("button", { type: "button", class: "secondary", on: { click: () => act(load) } }, "Reload")), box));
    await load();
  },

  async audit(root) {
    const verifyOut = h("div", { "data-testid": "audit-verify-out" });
    const rows = await call("audit").catch((e) => e);
    root.append(card("Audit chain", h("button", { type: "button", "data-testid": "audit-verify", on: { click: () => act(async () => {
      const res = await call("auditVerify");
      verifyOut.replaceChildren(h("p", {}, "Chain verification: ", pill(String(res.ok))), json(res));
    }) } }, "Verify chain"), verifyOut,
    rows instanceof Error ? h("p", { class: "muted" }, rows.message) : table(rows.slice(-300).reverse(), [
      { label: "seq", key: "seq" }, { label: "time", render: (r) => fmtTime(r.at) },
      { label: "tenant", key: "tenant_id" }, { label: "actor", key: "actor" }, { label: "action", key: "action" },
      { label: "outcome", key: "outcome" },
      { label: "resource", render: (r) => `${r.resource_type || ""} ${r.resource_id || ""}` }], { testid: "audit" })));
    const dlq = await call("dlq").catch((e) => e);
    root.append(card("Dead letters", dlq instanceof Error ? h("p", { class: "muted" }, dlq.message) : table(dlq, [
      { label: "id", render: (r) => r.dl_id ?? r.id }, { label: "kind", render: (r) => r.kind || r.topic || "" },
      { label: "reason", render: (r) => r.reason || r.error || "" }, { label: "time", render: (r) => fmtTime(r.created_at) },
      { label: "", render: (r) => h("button", { type: "button", class: "secondary", on: { click: () => act(async () => {
        await call("dlqReplay", { params: { dl_id: r.dl_id ?? r.id } });
        await render();
      }, "Replay requested") } }, "replay") }], { testid: "dlq" })));
  },
};

// ------------------------------------------------------------------ shell
function currentView() {
  const name = (location.hash || "#overview").slice(1);
  return Object.hasOwn(VIEWS, name) ? name : "overview";
}

// render() is async: a view whose data arrives after the user has moved on must not replace the newer
// view (found on PR #35, admin-ui-smoke [postgresql]: a late nodes render overwrote #domain). Each call
// takes a sequence number and only the latest one may touch the DOM.
let renderSeq = 0;

async function render() {
  const seq = ++renderSeq;
  const name = currentView();
  for (const a of document.querySelectorAll("#nav a")) a.classList.toggle("active", a.dataset.view === name);
  const root = h("div", { class: "view", "data-view": name });
  view().replaceChildren(h("p", { class: "muted" }, "Loading…"));
  let failed = null;
  try {
    await VIEWS[name](root);
  } catch (exc) {
    failed = exc;
  }
  if (seq !== renderSeq) return;   // superseded by a newer render
  if (failed) {
    view().replaceChildren(card("Could not load this view", h("p", { "data-testid": "view-error" }, failed.message || String(failed))));
  } else {
    view().replaceChildren(root);
  }
  document.body.dataset.ready = name;
}

function signOut(message) {
  renderSeq++;   // a render still in flight must not repaint the previous session's data after sign-out
  sessionStorage.removeItem(TOKEN_KEY);
  state.me = null;
  document.getElementById("status").replaceChildren();   // nothing of the previous session stays on screen
  view().replaceChildren();
  document.getElementById("login").hidden = false;
  document.getElementById("view").hidden = true;
  document.getElementById("nav").hidden = true;
  document.getElementById("logout").hidden = true;
  document.getElementById("who").textContent = "";
  if (message) notify(message, true);
}

async function signIn() {
  state.me = await call("whoami");
  document.getElementById("who").textContent = `${state.me.principal_id} · ${state.me.tenant_id} · ${state.me.roles.join(",")}`;
  document.getElementById("login").hidden = true;
  document.getElementById("view").hidden = false;
  document.getElementById("nav").hidden = false;
  document.getElementById("logout").hidden = false;
  await render();
}

function boot() {
  document.getElementById("login-form").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const input = document.getElementById("token");
    sessionStorage.setItem(TOKEN_KEY, input.value.trim());
    input.value = "";
    act(signIn);
  });
  document.getElementById("logout").addEventListener("click", () => signOut());
  window.addEventListener("hashchange", () => state.me && render());
  if (sessionStorage.getItem(TOKEN_KEY)) act(signIn);
}

if (typeof document !== "undefined") boot();
