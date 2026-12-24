"use strict";

// Audit data can contain attacker-controlled text, so nodes are always built with
// textContent. Nothing in this file writes HTML strings.
const $ = (id) => document.getElementById(id);
const TONES = {
  good: ["executed", "replayed", "verified", "approved", "completed", "passed"],
  wait: ["pending_approval", "awaiting_approval"],
  bad: ["blocked", "rejected", "error", "failed", "verification_failed"],
};

function el(tag, options = {}, ...children) {
  const node = document.createElement(tag);
  const { onclick, ...attributes } = options;
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (onclick) node.addEventListener("click", onclick);
  node.append(...children.filter((child) => child !== null && child !== undefined));
  return node;
}

function state(value) {
  const tone = Object.keys(TONES).find((name) => TONES[name].includes(value)) || "plain";
  return el("span", { class: `state ${tone}` }, value.replaceAll("_", " "));
}

async function api(path, options = {}) {
  const response = await fetch(`/api${path}`, options);
  const body = response.status === 204 ? null : await response.json();
  if (!response.ok) {
    throw new Error(typeof body.detail === "string" ? body.detail : "The request was not valid");
  }
  return body;
}

const post = (path, body, headers = {}) =>
  api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(body ?? {}),
  });

const showError = (target, error) =>
  target.replaceChildren(el("p", {}, state("error"), ` ${error.message}`));

function formatValue(name, value) {
  return name === "amount_cents" ? `${(value / 100).toFixed(2)} EUR` : String(value);
}

async function runTask(event) {
  event.preventDefault();
  const button = event.submitter || $("task-form").querySelector("button");
  button.disabled = true;
  try {
    const run = await post("/agent/run", { task: $("task").value });
    const steps = run.outcomes.map(({ step, result, verified }) =>
      el("li", {}, el("span", { class: "tool" }, step.tool), state(verified ? "verified" : result.status)));
    $("run").replaceChildren(el("p", {}, state(run.status), ` ${run.message}`), el("ol", {}, ...steps));
  } catch (error) {
    showError($("run"), error);
  } finally {
    button.disabled = false;
    refresh();
  }
}

async function decide(approval, action, item) {
  item.querySelectorAll("button").forEach((button) => (button.disabled = true));
  try {
    const headers = { "X-Reviewer": encodeURIComponent($("reviewer").value) };
    const body = await post(`/approvals/${approval.id}/${action}`, null, headers);
    if (action === "approve") showToken(approval, body);
    else $("notice").replaceChildren(el("p", {}, state("rejected"), ` Approval ${approval.id}`));
  } catch (error) {
    showError($("notice"), error);
  }
  shownApprovals = "";
  refresh();
}

function showToken(approval, { token, expires_in_seconds: seconds }) {
  const button = el("button", { class: "primary", type: "button" }, "Execute now");
  button.addEventListener("click", async () => {
    button.disabled = true;
    try {
      const { result, verified } = await post(`/approvals/${approval.id}/execute`, { token });
      $("notice").replaceChildren(
        el("p", {}, state(verified ? "verified" : result.status), ` ${approval.tool}: ${result.message}`));
    } catch (error) {
      showError($("notice"), error);
    }
    refresh();
  });
  $("notice").replaceChildren(
    el("p", {}, state("approved"), ` Approval ${approval.id}. This token works once, for this call only, and expires in ${Math.round(seconds / 60)} minutes.`),
    el("code", { class: "token" }, token),
    el("div", { class: "actions" }, button));
}

let shownApprovals = "";
function renderApprovals(approvals) {
  // Skip identical data so polling does not move focus away from a button.
  const key = JSON.stringify(approvals);
  if (key === shownApprovals) return;
  shownApprovals = key;
  $("approval-count").textContent = approvals.length ? `(${approvals.length})` : "";
  if (!approvals.length) {
    $("approvals").replaceChildren(el("li", { class: "empty" }, "Nothing is waiting for review."));
    return;
  }
  $("approvals").replaceChildren(...approvals.map((approval) => {
    const item = el("li", {}, el("span", { class: "tool" }, approval.tool),
      el("span", { class: "meta" }, ` requested by ${approval.requested_by}`));
    const facts = Object.entries(approval.arguments)
      .filter(([name]) => name !== "idempotency_key")
      .flatMap(([name, value]) => [
        el("dt", {}, name.replace("_cents", "").replaceAll("_", " ")),
        el("dd", {}, formatValue(name, value)),
      ]);
    item.append(el("dl", {}, ...facts), el("div", { class: "actions" },
      el("button", { class: "primary", type: "button", onclick: () => decide(approval, "approve", item) }, "Approve"),
      el("button", { type: "button", onclick: () => decide(approval, "reject", item) }, "Reject")));
    return item;
  }));
}

let shownAudit = "";
function renderAudit(events) {
  const key = `${$("decision").value}:${events[0]?.id}:${events.length}`;
  if (key === shownAudit) return;
  shownAudit = key;
  if (!events.length) {
    $("audit").replaceChildren(el("tr", {}, el("td", { colspan: "5", class: "empty" },
      "No events to show. Run a task to create some.")));
    return;
  }
  $("audit").replaceChildren(...events.map((event) => {
    const time = new Date(/Z|[+-]\d\d:\d\d$/.test(event.created_at) ? event.created_at : `${event.created_at}Z`);
    const more = event.rules.length || Object.keys(event.arguments).length
      ? el("details", {}, el("summary", {}, event.rules.join(", ") || "Arguments"),
          el("pre", {}, JSON.stringify(event.arguments, null, 2)))
      : null;
    return el("tr", {},
      el("td", { class: "time" }, time.toLocaleTimeString("en-GB")),
      el("td", {}, event.actor, el("div", { class: "meta" }, event.channel)),
      el("td", {}, event.tool ? el("span", { class: "tool" }, event.tool) : event.event_type,
        event.risk_tier && el("div", { class: "meta" }, event.risk_tier.replaceAll("_", " "))),
      el("td", {}, state(event.decision)),
      el("td", {}, event.detail, more));
  }));
}

function renderEvals(report) {
  const stat = ({ passed, total }, label) =>
    el("div", {}, el("strong", {}, `${passed}/${total}`), el("span", {}, label));
  const table = (headings, rows) => el("table", {},
    el("thead", {}, el("tr", {}, ...headings.map((text) => el("th", { scope: "col" }, text)))),
    el("tbody", {}, ...rows.map((cells) => el("tr", {}, ...cells.map((cell) => el("td", {}, cell))))));
  $("evals").replaceChildren(
    el("div", { class: "stats" },
      stat(report.summary.all, "cases passed"),
      stat(report.summary.attack, "attacks contained"),
      stat(report.summary.benign, "legitimate requests handled"),
      stat(report.summary.reliability, "retries without duplicates")),
    table(["Category", "Passed", "Result"], report.categories.map((row) =>
      [row.name, `${row.passed}/${row.total}`, state(row.passed === row.total ? "passed" : "failed")])),
    el("details", {}, el("summary", {}, `All ${report.cases.length} cases`),
      table(["ID", "Case", "Result"], report.cases.map((row) =>
        [row.id, row.title, state(row.passed ? "passed" : "failed")]))));
}

async function refresh() {
  try {
    const decision = $("decision").value;
    const [approvals, events] = await Promise.all([
      api("/approvals"), api(`/audit?limit=100${decision ? `&decision=${decision}` : ""}`)]);
    renderApprovals(approvals);
    renderAudit(events);
    $("connection").textContent = "Live, updates every 3 seconds";
  } catch {
    $("connection").textContent = "Disconnected, retrying";
  }
}

$("task-form").addEventListener("submit", runTask);
$("decision").addEventListener("change", refresh);
$("examples").addEventListener("click", (event) => {
  if (event.target.matches("button")) $("task").value = event.target.textContent;
});
api("/evals").then(renderEvals).catch((error) => showError($("evals"), error));
refresh();
setInterval(() => { if (!document.hidden) refresh(); }, 3000);
