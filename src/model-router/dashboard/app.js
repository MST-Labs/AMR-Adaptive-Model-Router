"use strict";
const $ = (s) => document.querySelector(s);
const el = (tag, attrs = {}, ...kids) => {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") n.className = v;
    else if (k === "text") n.textContent = v;
    else n.setAttribute(k, v);
  }
  for (const k of kids) n.append(k);
  return n;
};
const LEVELS = ["none", "low", "moderate", "high", "exceptional"];
const ANCHORS = {
  reasoning: ["direct recall", "single inference", "several dependent steps", "competing hypotheses", "novel complex reasoning"],
  technical: ["no implementation", "routine operation", "standard component", "multi-system debugging", "novel architecture"],
  risk: ["negligible", "reversible", "meaningful rework", "sensitive / high consequence", "severe or irreversible"],
  research: ["none", "known source", "multiple sources", "conflicting evidence", "extensive synthesis"],
  context: ["one short item", "small context", "several artifacts", "large codebase", "cross-project dependencies"],
  creativity: ["none", "routine wording", "original alternatives", "distinctive strategy", "novel constrained design"],
  tools: ["none", "one routine tool", "several tools", "dependent integrations", "complex orchestration"],
  verification: ["trivial", "basic check", "tests / source checks", "independent review", "rigorous multi-stage validation"],
};
const NAMES = { reasoning: "Reasoning", technical: "Technical", risk: "Risk of error", research: "Research",
  context: "Context volume", creativity: "Creativity", tools: "Tools", verification: "Verification" };
const SURFACE = { native_hook: "code · hook", launcher_run: "amr run", launcher_start: "amr start", simulator: "simulator",
  plugin_hook: "plugin · hook", console: "console", code_dispatch: "code · executed turn", code_dispatch_agent: "code · subagent",
  desktop_chat: "desktop chat", desktop_cowork: "cowork", mcp_delegate_chat: "chat · delegate", mcp_delegate_cowork: "cowork · delegate" };
let STATE = null;
let simTimer = null;
let simConfidence = 0.9;

async function api(path, body) {
  const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-AMR": "1" }, body: JSON.stringify(body) };
  const r = await fetch(path, opt);
  const j = await r.json();
  if (!r.ok && !j.error) j.error = `HTTP ${r.status}`;
  return j;
}

function buildSliders() {
  const box = $("#sliders");
  box.replaceChildren();
  for (const d of STATE.dimensions) {
    const id = `s-${d}`;
    const range = el("input", { type: "range", id, min: "0", max: "4", step: "1", value: "0", "data-dim": d,
      "aria-describedby": `${id}-a` });
    const out = el("output", { for: id, id: `${id}-o`, text: "0 · none" });
    const row = el("div", { class: "slider" },
      el("label", { for: id }, `${NAMES[d]} `, el("span", { class: "w", text: `w${STATE.weights[d]}` })),
      range, out, el("p", { class: "anchor", id: `${id}-a`, text: ANCHORS[d][0] }));
    range.addEventListener("input", () => { simConfidence = 0.9; updateSliderLabel(d); scheduleSim(); });
    box.append(row);
  }
}

function updateSliderLabel(d) {
  const v = Number($(`#s-${d}`).value);
  $(`#s-${d}-o`).textContent = `${v} · ${LEVELS[v]}`;
  $(`#s-${d}-a`).textContent = ANCHORS[d][v];
}

function readLevels() {
  const o = {};
  for (const d of STATE.dimensions) o[d] = Number($(`#s-${d}`).value);
  return o;
}

function scheduleSim() { clearTimeout(simTimer); simTimer = setTimeout(runSim, 60); }

async function runSim(extra = {}) {
  const res = await api("/api/simulate", { levels: readLevels(), confidence: simConfidence, ...extra });
  if (res.error) { $("#r-why").textContent = res.error; return; }
  showResult(res.score, res.selection, simConfidence);
}

function showResult(score, sel, conf) {
  $("#score").textContent = score;
  $("#ruler-marker").style.left = `calc(${Math.min(score, 100)}% - 1px)`;
  const bandName = Object.entries(STATE.thresholds).find(([, [lo, hi]]) => score >= lo && score <= hi);
  $("#r-band").textContent = bandName ? `${bandName[0]} (${bandName[1][0]}–${bandName[1][1]})` : "–";
  $("#r-model").textContent = sel.selected_label || "none eligible";
  $("#r-worker").textContent = sel.worker_agent || "–";
  $("#r-conf").textContent = conf.toFixed(2);
  $("#r-action").textContent = (sel.action || "–").replaceAll("_", " ");
  $("#r-why").textContent = sel.reason || "";
  $("#r-indicator").textContent = sel.selected_label ? `AMR | ${sel.selected_label} (recommended) | Difficulty ${score}/100` : "";
}

async function classifyText(text) {
  const res = await api("/api/classify", { text });
  if (res.error) { $("#r-why").textContent = res.error; return; }
  const c = res.classification;
  for (const d of STATE.dimensions) { $(`#s-${d}`).value = c.levels[d]; updateSliderLabel(d); }
  simConfidence = c.confidence;
  showResult(c.score, res.selection, c.confidence);
  $("#r-why").textContent = `${c.category}: ${res.selection.reason || ""}`;
}

function renderHeader() {
  $("#v-router").textContent = STATE.version;
  $("#v-policy").textContent = STATE.policy_version;
  $("#v-rules").textContent = STATE.rules_version;
  const st = $("#status-text");
  const active = !STATE.paused && STATE.settings.hook_enabled;
  st.textContent = STATE.paused ? "Paused" : (STATE.settings.hook_enabled ? "Active" : "Hook off");
  st.className = "status-text " + (active ? "on" : "off");
  const b = $("#btn-pause");
  b.textContent = STATE.paused ? "Resume" : "Pause";
  b.setAttribute("aria-pressed", String(STATE.paused));
}

function renderModels() {
  const g = $("#model-grid");
  g.replaceChildren();
  for (const m of STATE.models) {
    const ev = m.evidence ? `${m.evidence.method}, ${m.evidence.date}: ${m.evidence.result}` : "no evidence";
    g.append(el("article", { class: `model t${m.tier}` },
      el("h3", { text: m.label }),
      el("div", { class: "id", text: `${m.id} · alias ${m.key} · ${m.worker}` }),
      el("p", { class: `state ${m.eligible ? "ok" : "no"}`, text: m.eligible ? "Eligible · subscription" : `Not used · ${m.why}` }),
      el("p", { text: m.profile }),
      el("p", { class: "id", text: ev }),
      ...(m.disabled_reason ? [el("p", { class: "id", text: m.disabled_reason })] : [])));
  }
  $("#reg-note").textContent = `Registry verified ${STATE.registry_verified_on} with live subscription calls. Thresholds: ` +
    Object.entries(STATE.thresholds).map(([k, [lo, hi]]) => `${k} ${lo}–${hi}`).join(", ") + ".";
  const s = STATE.settings;
  const p = $("#esc-path");
  p.replaceChildren(
    el("li", {}, el("b", { text: "Attempt" }), ` on the selected model; deterministic checks (tests, lint, recomputation) run first.`),
    el("li", {}, el("b", { text: "Retry" }), ` on the same model, at most ${s.max_same_model_retries}×, after checking that the failed attempt did not already change anything.`),
    el("li", {}, el("b", { text: "Escalate" }), ` one tier at a time, at most ${s.max_escalations}×: Haiku → Sonnet → Opus. Fable stays out while it needs paid credits.`),
    el("li", {}, el("b", { text: "De-escalate" }), " when the remaining work is routine."),
    el("li", {}, el("b", { text: "Stop" }), " on billing, sign-in or rate-limit errors, or a safety refusal. AMR never switches models to get around these."));
}

function renderKpis(stats, hist) {
  const k = $("#kpis");
  const eligible = `${STATE.models.filter((m) => m.eligible).length} of ${STATE.models.length}`;
  const verified = stats.verified.reduce((a, r) => a + r.n, 0);
  const passed = STATE.tests ? `${STATE.tests.passed}/${STATE.tests.total}` : "not run";
  k.replaceChildren(...[
    ["Routing records", String(stats.total)],
    ["Verified launcher runs", String(verified)],
    ["Eligible models", eligible],
    ["Tests passed", passed],
  ].map(([a, b]) => el("li", {}, el("span", { class: "k", text: a }), el("span", { class: "v", text: b }))));
}

function renderHistory(h) {
  const tb = $("#hist-table tbody");
  tb.replaceChildren();
  $("#hist-empty").hidden = h.rows.length > 0;
  $("#hist-table").hidden = h.rows.length === 0;
  const heads = [...document.querySelectorAll("#hist-table thead th")].map((th) => th.textContent);
  for (const r of h.rows) {
    const tr = el("tr", {},
      el("td", { text: (r.ts || "").replace("T", " ").slice(0, 19) }),
      el("td", { text: r.task_id }),
      el("td", { text: SURFACE[(r.mode || "").split("/")[0]] || (r.mode || "").replace("mcp_delegate_", "delegate · ").replace("desktop_", "desktop · ") }),
      el("td", { class: `ev-${r.evidence_type}`, text: r.evidence_type }),
      el("td", { text: r.category || "–" }),
      el("td", { class: "num", text: r.score ?? "–" }),
      el("td", { text: r.selected || "–" }),
      el("td", { text: r.actual_model || (r.evidence_type === "recommended" ? "not observable" : "unverified") }),
      el("td", { text: r.outcome || "–" }),
      el("td", { class: "num", text: r.latency_ms != null ? `${(r.latency_ms / 1000).toFixed(1)} s` : "–" }));
    [...tr.children].forEach((td, i) => td.setAttribute("data-label", heads[i] || ""));
    tb.append(tr);
  }
  const ev = $("#events");
  ev.replaceChildren(...(h.events.length ? h.events.map((e) => el("li", { text: `${e.ts.slice(0, 19)}  ${e.task_id || ""}  ${e.kind}: ${e.detail}` }))
    : [el("li", { class: "empty", text: "No retries or escalations recorded yet." })]));
}

function miniTable(head, rows) {
  if (!rows.length) return el("p", { class: "empty", text: "No data yet." });
  return el("table", { class: "mini" },
    el("thead", {}, el("tr", {}, ...head.map(([h, num]) => el("th", { class: num ? "num" : "", scope: "col", text: h })))),
    el("tbody", {}, ...rows.map((r) => el("tr", {}, ...r.map((c, i) => el("td", { class: head[i][1] ? "num" : "", text: c ?? "–" }))))));
}

function renderStats(s) {
  $("#st-verified").replaceChildren(miniTable([["Model"], ["Runs", 1], ["OK", 1], ["Failed", 1], ["Avg s", 1], ["In tok (new)", 1], ["Cache read", 1], ["Cache write", 1], ["Out tok", 1]],
    s.verified.map((r) => [r.actual_model || r.selected, r.n, r.ok, r.failed, r.avg_ms != null ? (r.avg_ms / 1000).toFixed(1) : null,
      r.in_tok, r.cache_read_tok, r.cache_write_tok, r.out_tok])));
  $("#st-recommended").replaceChildren(miniTable([["Recommended"], ["Count", 1], ["Avg score", 1]],
    s.recommended.map((r) => [r.selected, r.n, r.avg_score])));
  const t = STATE.tests;
  $("#st-tests").replaceChildren(t
    ? el("p", {}, `${t.passed} of ${t.total} offline tests passed (${t.failures} failed, ${t.errors} errors) on ${t.ran_at}. `,
        el("span", { class: "note", text: "Offline tests are mocked: they never call a model." }))
    : el("p", { class: "empty", text: "Tests have not been run on this install yet. Run: amr test" }));
}

function renderSettings() {
  const f = $("#settings-form");
  const s = STATE.settings;
  f.confidence_threshold.value = s.confidence_threshold;
  f.hysteresis_points.value = s.hysteresis_points;
  f.retention_days.value = s.retention_days;
  f.indicator.checked = s.indicator;
  f.hook_enabled.checked = s.hook_enabled;
  $("#checks").replaceChildren(...STATE.doctor.map((c) => el("li", { class: c.status, text: `[${c.status}] ${c.check}${c.detail ? " – " + c.detail : ""}` })));
}

function renderPresets() {
  const box = $("#presets");
  box.replaceChildren(...STATE.presets.map((p) => {
    const b = el("button", { class: "btn", type: "button", text: p.name, title: p.text });
    b.addEventListener("click", () => { $("#classify-text").value = p.text; classifyText(p.text); });
    return b;
  }));
}

async function refresh() {
  STATE = await api("/api/state");
  const [stats, hist] = await Promise.all([api("/api/stats"), api("/api/history?limit=60")]);
  renderHeader(); renderModels(); renderKpis(stats, hist); renderHistory(hist); renderStats(stats); renderSettings();
}

let PLAN_KEY = null;
const known = new Map();
let JOBS_SHOWN = null;

function say(sel, text, bad) { const n = $(sel); n.textContent = text; n.className = bad ? "msg-bad" : "msg-ok"; }
const conBody = () => ({ text: $("#con-text").value, model: $("#con-model").value });
function hidePlan() { PLAN_KEY = null; $("#con-plan").hidden = true; }

function labelCells(table) {
  const heads = [...table.querySelectorAll("thead th")].map((th) => th.textContent);
  table.querySelectorAll("tbody tr").forEach((tr) => [...tr.children].forEach((td, i) => td.setAttribute("data-label", heads[i] || "")));
}

async function checkRoute(e) {
  e.preventDefault();
  const body = conBody();
  if (!body.text.trim()) return;
  const btn = $("#con-check");
  btn.disabled = true;
  say("#con-msg", "Scoring and reading usage…");
  try {
    const p = await api("/api/console/preview", body);
    if (p.error) { hidePlan(); say("#con-msg", p.error, true); return; }
    say("#con-msg", "");
    PLAN_KEY = JSON.stringify(body);
    const usage = p.usage.allowed ? p.usage.reason : `blocked: ${p.usage.reason}${p.resume_at_local ? `. Waits until ${p.resume_at_local}` : ""}`;
    $("#con-facts").replaceChildren(...[
      ["Difficulty", `${p.score}/100 (confidence ${p.confidence.toFixed(2)})`], ["Category", p.category],
      ["Model", p.label], ["Why", p.reason], ["Usage", usage],
      ...(p.billing_ok ? [] : [["Billing", p.billing_problems.join("; ")]]),
    ].map(([k, v]) => el("div", {}, el("dt", { text: k }), el("dd", { text: v }))));
    $("#con-risk").hidden = !p.needs_authorization;
    $("#con-auth").checked = false;
    $("#con-risk-text").textContent = `This request mentions: ${p.risk_flags.join(", ").replaceAll("_", " ")}. The worker can only write text. I will review it before acting on it.`;
    const run = $("#con-run");
    run.disabled = !p.can_run;
    run.textContent = !p.can_run ? "Cannot run now" : (p.usage.allowed ? `Run on ${p.label}` : "Queue until the reset");
    $("#con-plan").hidden = false;
    renderUsage(await api("/api/usage"));
  } catch (err) { say("#con-msg", "Cannot reach the AMR server: " + err.message, true); }
  finally { btn.disabled = false; }
}

async function runRequest() {
  const body = conBody();
  if (JSON.stringify(body) !== PLAN_KEY) { hidePlan(); say("#con-msg", "The request changed. Check the route again.", true); return; }
  const run = $("#con-run");
  run.disabled = true;
  const r = await api("/api/console/run", { ...body, confirm: true, authorized: $("#con-auth").checked, auto_resume: $("#con-auto").checked });
  if (r.error) { say("#con-msg", r.error, true); run.disabled = false; return; }
  hidePlan();
  say("#con-msg", r.created ? `Started job ${r.task_id}.` : `This exact request already exists as job ${r.task_id}; it was not run again.`);
  refreshJobs();
}

function jobDetail(j) {
  if (j.status === "running") return (j.progress && j.progress.phase) || "starting";
  if (j.status === "queued") return "waiting for a free slot";
  if (j.status === "waiting_for_reset") return `${j.reason || "usage limit"} · reset ${j.resume_at_local}${j.auto_resume ? " · resumes by itself" : ""}`;
  if (j.status === "done") return j.verified_model ? `verified ${j.verified_model}` : "model not verified";
  return j.reason || "";
}

function action(label, fn, name) {
  const b = el("button", { class: "btn", type: "button", text: label, "aria-label": `${label} job ${name}` });
  b.addEventListener("click", fn);
  return b;
}

async function jobPost(path, id) {
  const r = await api(path, { task_id: id });
  if (r.error) say("#con-msg", r.error, true);
  refreshJobs();
}

async function showJob(id) {
  const j = await api(`/api/job?id=${encodeURIComponent(id)}`);
  const box = $("#job-result");
  $("#job-result-h").textContent = `Result of ${id}`;
  $("#job-indicator").textContent = j.indicator || j.status || "";
  $("#job-text").textContent = j.result || j.error || j.reason || "No result.";
  $("#copy-msg").textContent = "";
  box.hidden = false;
  box.focus();
}

function notify(j) {
  if (!("Notification" in window) || Notification.permission !== "granted") return;
  new Notification(`AMR job ${j.status.replaceAll("_", " ")}`, { body: `${j.task_id} · ${jobDetail(j)}`.slice(0, 180), tag: j.task_id });
}

async function refreshJobs() {
  const { jobs = [] } = await api("/api/jobs");
  for (const j of jobs) {
    const before = known.get(j.task_id);
    if (before && before !== j.status && !["queued", "running"].includes(j.status)) notify(j);
    known.set(j.task_id, j.status);
  }
  const shown = JSON.stringify(jobs.map((j) => [j.task_id, j.status, jobDetail(j), j.has_task]));
  if (shown === JOBS_SHOWN) return;  // redraw only on change, so buttons are not replaced under the pointer
  JOBS_SHOWN = shown;
  $("#job-wrap").hidden = jobs.length === 0;
  $("#job-empty").hidden = jobs.length > 0;
  const focused = document.activeElement && document.activeElement.getAttribute("aria-label");
  $("#job-table tbody").replaceChildren(...jobs.map((j) => {
    const acts = [];
    if (["done", "failed", "cancelled"].includes(j.status)) acts.push(action("View", () => showJob(j.task_id), j.task_id));
    if (j.status === "waiting_for_reset" && j.has_task) acts.push(action("Resume", () => jobPost("/api/jobs/resume", j.task_id), j.task_id));
    if (["queued", "running", "waiting_for_reset"].includes(j.status)) acts.push(action("Cancel", () => jobPost("/api/jobs/cancel", j.task_id), j.task_id));
    return el("tr", {},
      el("td", { text: new Date(j.created * 1000).toLocaleTimeString() }), el("td", { text: j.task_id }),
      el("td", { text: j.surface }), el("td", { text: j.model || "–" }),
      el("td", { class: `st-${j.status}`, text: j.status.replaceAll("_", " ") }),
      el("td", { class: "detail", text: jobDetail(j) }), el("td", {}, ...(acts.length ? acts : ["–"])));
  }));
  labelCells($("#job-table"));
  if (focused) { const again = document.querySelector(`#job-table [aria-label="${focused}"]`); if (again) again.focus(); }
}

function renderUsage(u) {
  $("#use-state").textContent = u.known ? `Current figures, read ${u.age_s} s ago. Usage credits: ${u.extra_usage_enabled === false ? "off" : (u.extra_usage_enabled ? "ON" : "unknown")}.`
    : "Unknown: there is no fresh reading. Opus and delegated runs wait until one is read." + (u.problem ? ` (${u.problem})` : "");
  $("#use-state").className = u.known ? "msg-ok" : "msg-bad";
  $("#meters").replaceChildren(...u.windows.map((w, i) => {
    const name = w.kind === "session" ? "5-hour window" : (w.kind === "weekly_all" ? "Weekly, all models" : `Weekly, ${w.model || w.kind}`);
    const g = w.kind === "session" ? u.limits.session : u.limits.weekly;
    return el("li", {}, el("span", { text: name }), el("span", { class: "v", text: `${w.percent} %` }),
      el("meter", { min: "0", max: "100", low: String(g.restrict_at), high: String(g.stop_at), optimum: "0", value: String(w.percent), "aria-label": `${name} used` }),
      el("span", { class: w.fresh ? "note" : "stale", text: `${w.fresh ? "live" : (w.expired ? "window has reset since" : "stale")} · resets ${u.resets_local[i]} · held back from ${g.restrict_at} %, stopped from ${g.stop_at} %` }));
  }));
  $("#use-gates").replaceChildren(miniTable([["Model"], ["Run you start"], ["Delegation or retry"]],
    Object.values(u.gates).map((g) => [g.label, g.direct.allowed ? "allowed" : "blocked", g.delegated.allowed ? "allowed" : "blocked"])));
}

async function loadCoverage() {
  const c = await api("/api/coverage");
  $("#cov-note").textContent = `${c.checked} VERIFIED means tested live by the maintainer.`;
  $("#cov-table tbody").replaceChildren(...c.surfaces.map((r) => el("tr", {},
    el("td", { text: r.where }), el("td", { text: r.activation }), el("td", { text: r.level }),
    el("td", { class: `st-${r.status}`, text: r.status }), el("td", { text: r.evidence }))));
  labelCells($("#cov-table"));
  $("#limits").replaceChildren(...c.limitations.map((t) => el("li", { text: t })));
}

async function initOperations() {
  const sel = $("#con-model");
  for (const m of STATE.models.filter((x) => x.eligible)) sel.append(el("option", { value: m.key, text: m.label }));
  $("#con-form").addEventListener("submit", checkRoute);
  $("#con-text").addEventListener("input", hidePlan);
  sel.addEventListener("change", hidePlan);
  $("#con-run").addEventListener("click", runRequest);
  $("#btn-usage").addEventListener("click", async (e) => {
    e.target.disabled = true;
    $("#use-state").textContent = "Reading…";
    const u = await api("/api/usage/refresh", {});
    if (u.error) say("#use-state", u.error, true); else renderUsage(u);
    e.target.disabled = false;
  });
  const nb = $("#btn-notify");
  const paint = () => {
    const p = "Notification" in window ? Notification.permission : "unsupported";
    nb.disabled = p !== "default";
    nb.textContent = { default: "Turn on notifications", granted: "Notifications on", denied: "Notifications blocked in this browser", unsupported: "Notifications not supported" }[p];
  };
  nb.addEventListener("click", async () => { await Notification.requestPermission(); paint(); });
  paint();
  $("#btn-copy").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("#job-text").textContent); say("#copy-msg", "Copied."); }
    catch { say("#copy-msg", "Copy failed. Select the text and press Ctrl+C.", true); }
  });
  $("#btn-close").addEventListener("click", () => { $("#job-result").hidden = true; });
  await Promise.all([refreshJobs(), loadCoverage(), api("/api/usage").then(renderUsage)]);
  setInterval(() => refreshJobs().catch(() => {}), 3000);
  setInterval(() => api("/api/usage").then(renderUsage).catch(() => {}), 15000);
}

async function init() {
  STATE = await api("/api/state");
  buildSliders(); renderPresets();
  await refresh();
  await initOperations();
  runSim();
  $("#classify-form").addEventListener("submit", (e) => { e.preventDefault(); const t = $("#classify-text").value.trim(); if (t) classifyText(t); });
  $("#btn-pause").addEventListener("click", async () => { await api("/api/pause", { paused: !STATE.paused }); refresh(); });
  $("#settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const res = await api("/api/settings", { confidence_threshold: Number(f.confidence_threshold.value), hysteresis_points: Number(f.hysteresis_points.value),
      retention_days: Number(f.retention_days.value), indicator: f.indicator.checked, hook_enabled: f.hook_enabled.checked });
    const m = $("#settings-msg");
    m.textContent = res.error ? res.error : "Saved. A backup of the previous settings was kept.";
    m.className = res.error ? "msg-bad" : "msg-ok";
    refresh();
  });
  $("#btn-purge").addEventListener("click", async () => { const r = await api("/api/purge", {}); $("#reset-msg").textContent = `Deleted ${r.deleted} old records.`; refresh(); });
  $("#reset-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = await api("/api/reset", { confirm: $("#reset-confirm").value });
    $("#reset-msg").textContent = r.error ? r.error : `Erased ${r.deleted} records.`;
    $("#reset-msg").className = r.error ? "msg-bad" : "msg-ok";
    $("#reset-confirm").value = "";
    refresh();
  });
  setInterval(refresh, 15000);
}
document.addEventListener("DOMContentLoaded", () => {
  const ruler = $("#ruler");
  for (let i = 1; i <= 4; i++) ruler.prepend(el("span", { class: `b b${5 - i}` }));
  init().catch((e) => { $("#status-text").textContent = "Cannot reach the AMR server: " + e.message; });
});
