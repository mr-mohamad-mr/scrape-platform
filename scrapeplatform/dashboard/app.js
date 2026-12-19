// Monitoring dashboard: plain ES modules, no build step, no dependencies.
// All API data is rendered with textContent (never innerHTML), so scraped
// URLs, error strings and bodies cannot inject markup.
import {
  STATUSES, buildJobsQuery, cadence, errorMessage, formatDuration, formatNumber,
  parseExtractRules, relativeTime, sparklinePath, statusClass, successRate, truncate,
} from "./lib.js";

// API lives one level above /dashboard/, which also works behind a path prefix.
const API = new URL("..", window.location.href);
const PAGE = 25;
const state = { status: "", q: "", offset: 0, timer: null, every: 5000, inflight: false };

const $ = (id) => document.getElementById(id);

/** Tiny DOM builder: el("td", {class: "x"}, "text", childNode). */
function el(tag, attrs = {}, ...children) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") n.className = v;
    else if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else n.setAttribute(k, v === true ? "" : String(v));
  }
  for (const c of children) n.append(c instanceof Node ? c : document.createTextNode(String(c ?? "")));
  return n;
}

async function api(path, opts = {}) {
  const res = await fetch(new URL(path.replace(/^\//, ""), API), {
    headers: opts.body ? { "content-type": "application/json" } : {},
    ...opts,
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  if (res.status === 204) return null;
  const ct = res.headers.get("content-type") || "";
  const data = ct.includes("json") ? await res.json() : await res.text();
  if (!res.ok) throw new Error(errorMessage(res.status, data));
  return data;
}

function emptyRow(cols, text) {
  return el("tr", {}, el("td", { colspan: cols, class: "empty" }, text));
}

// ------------------------------------------------------------------ renderers
function renderKpis(stats, workers) {
  const by = stats.by_status;
  const alive = workers.filter((w) => w.alive);
  const rate = successRate(by);
  const tiles = [
    ["Queued", formatNumber(by.queued)],
    ["Running", formatNumber(by.running)],
    ["Succeeded", formatNumber(by.succeeded)],
    ["Failed", formatNumber(by.failed)],
    ["Success rate", rate === null ? "–" : `${rate.toFixed(1)}%`],
    ["Queue lag", formatDuration((stats.oldest_ready_age_s ?? 0) * 1000)],
    ["Workers", `${alive.length}`],
    ["Capacity", `${alive.reduce((a, w) => a + w.inflight, 0)} / ${alive.reduce((a, w) => a + w.concurrency, 0)}`],
  ];
  $("kpis").replaceChildren(...tiles.map(([k, v]) => el("div", { class: "kpi" }, el("div", { class: "k" }, k), el("div", { class: "v" }, v))));
}

function renderThroughput(ts) {
  $("spark-ok").setAttribute("d", sparklinePath(ts.buckets.map((b) => b.succeeded), 600, 80));
  $("spark-bad").setAttribute("d", sparklinePath(ts.buckets.map((b) => b.failed), 600, 80));
  const total = ts.buckets.reduce((a, b) => a + b.succeeded, 0);
  $("latency").textContent = `${formatNumber(total)} ok · p50 ${formatDuration(ts.latency_p50_ms)} · p95 ${formatDuration(ts.latency_p95_ms)}`;
}

function renderWorkers(workers) {
  const now = Date.now();
  $("workers-count").textContent = `${workers.filter((w) => w.alive).length} alive`;
  $("workers").replaceChildren(...(workers.length ? workers.map((w) => el("tr", {},
    el("td", { class: "mono", title: w.id }, truncate(w.id, 28)),
    el("td", {}, el("span", { class: w.alive ? "badge badge-alive" : "badge badge-gone" }, w.alive ? "alive" : w.stopped ? "stopped" : "lost")),
    el("td", {}, `${w.inflight} / ${w.concurrency}`),
    el("td", {}, formatNumber(w.succeeded)),
    el("td", {}, formatNumber(w.failed)),
    el("td", { title: w.last_seen }, relativeTime(w.last_seen, now)),
  )) : [emptyRow(6, "No workers have reported yet. Start one with: python -m scrapeplatform.cli worker")]));
}

function renderJobs(jobs) {
  const now = Date.now();
  // The URL is a native <button>, so job details open from the keyboard too
  // (Tab + Enter/Space); a click anywhere else on the row still works for mice.
  $("jobs").replaceChildren(...(jobs.length ? jobs.map((j) => el("tr", { class: "clickable", onclick: () => openJob(j.id) },
    el("td", {}, el("span", { class: statusClass(j.status) }, j.status)),
    el("td", { class: "url", title: j.spec.url },
      el("button", { type: "button", class: "linkish", "aria-label": `Details for job ${j.spec.url}`,
                     onclick: (e) => { e.stopPropagation(); openJob(j.id); } }, j.spec.url)),
    el("td", {}, j.spec.priority),
    el("td", {}, `${j.attempts} / ${j.spec.max_attempts}`),
    el("td", { title: j.updated_at }, relativeTime(j.updated_at, now)),
    el("td", { class: "err", title: j.last_error || "" }, j.last_error ? truncate(j.last_error, 60) : ""),
    el("td", {}, ["queued", "running"].includes(j.status)
      ? el("button", { type: "button", class: "danger", onclick: (e) => { e.stopPropagation(); cancelJob(j.id); } }, "Cancel")
      : ["failed", "cancelled"].includes(j.status)
        ? el("button", { type: "button", class: "ghost", onclick: (e) => { e.stopPropagation(); retryJob(j.id); } }, "Retry")
        : ""),
  )) : [emptyRow(7, state.q || state.status ? "No jobs match this filter." : "No jobs yet. Submit one above.")]));
  $("page").textContent = `${state.offset + 1}–${state.offset + jobs.length}`;
  $("prev").disabled = state.offset === 0;
  $("next").disabled = jobs.length < PAGE;
}

function renderSchedules(list) {
  const now = Date.now();
  $("schedules").replaceChildren(...(list.length ? list.map((s) => el("tr", {},
    el("td", {}, s.name, " ", s.enabled ? "" : el("span", { class: "badge badge-paused" }, "paused")),
    el("td", { class: "mono" }, cadence(s)),
    el("td", { class: "url", title: s.spec.url }, s.spec.url),
    el("td", { title: s.next_run_at }, s.enabled ? relativeTime(s.next_run_at, now) : "–"),
    el("td", {}, formatNumber(s.run_count)),
    el("td", {}, formatNumber(s.skipped)),
    el("td", {},
      el("button", { type: "button", class: "ghost", onclick: () => act(`/schedules/${s.id}/${s.enabled ? "pause" : "resume"}`, "POST") }, s.enabled ? "Pause" : "Resume"),
      " ",
      el("button", { type: "button", class: "danger", onclick: () => confirm(`Delete schedule "${s.name}"?`) && act(`/schedules/${s.id}`, "DELETE") }, "Delete")),
  )) : [emptyRow(7, "No schedules.")]));
}

// ------------------------------------------------------------------- actions
async function act(path, method) {
  try { await api(path, { method }); } catch (e) { alert(e.message); }
  refresh();
}

async function cancelJob(id) { await act(`/jobs/${id}/cancel`, "POST"); }

async function retryJob(id) { await act(`/jobs/${id}/retry`, "POST"); }

async function openJob(id) {
  const d = $("detail");
  $("d-id").textContent = id;
  const body = $("d-body");
  body.replaceChildren(el("p", { class: "muted" }, "loading…"));
  if (!d.open) d.showModal();
  try {
    const job = await api(`/jobs/${id}`);
    const kv = el("dl", { class: "kv" });
    const add = (k, v) => kv.append(el("dt", {}, k), el("dd", {}, v));
    add("Status", el("span", { class: statusClass(job.status) }, job.status));
    add("URL", job.spec.url);
    add("Method", job.spec.method);
    add("Attempts", `${job.attempts} / ${job.spec.max_attempts}`);
    add("Created", job.created_at);
    add("Updated", job.updated_at);
    if (job.lease_owner) add("Leased by", job.lease_owner);
    if (job.spec.tags.length) add("Tags", job.spec.tags.join(", "));
    if (job.last_error) add("Last error", job.last_error);
    const parts = [kv];
    if (job.status === "succeeded") {
      const r = await api(`/jobs/${id}/result`);
      const rk = el("dl", { class: "kv" });
      const radd = (k, v) => rk.append(el("dt", {}, k), el("dd", {}, v));
      radd("HTTP", r.status_code);
      radd("Final URL", r.final_url);
      radd("Size", `${formatNumber(r.content_length)} bytes`);
      radd("Fetch time", formatDuration(r.elapsed_ms));
      radd("Worker", r.worker_id);
      if (r.meta.proxy) radd("Proxy", r.meta.proxy);
      parts.push(el("h2", {}, "Result"), rk);
      if (r.meta.extracted) parts.push(el("h2", {}, "Extracted"), el("pre", {}, JSON.stringify(r.meta.extracted, null, 2)));
      parts.push(el("h2", {}, "Body (first 4 KB)"), el("pre", {}, truncate(r.body, 4096)));
    }
    parts.push(el("h2", {}, "Spec"), el("pre", {}, JSON.stringify(job.spec, null, 2)));
    body.replaceChildren(...parts);
  } catch (e) {
    body.replaceChildren(el("p", { class: "msg err" }, e.message));
  }
}

async function submitForm(ev) {
  ev.preventDefault();
  const form = ev.target;
  const f = Object.fromEntries(["url", "priority", "max_attempts", "kind", "cadence", "sched_name", "rules"]
    .map((n) => [n, form.elements.namedItem(n)]));
  const msg = $("form-msg");
  msg.className = "msg";
  msg.textContent = "";
  try {
    const spec = {
      url: f.url.value.trim(),
      priority: Number(f.priority.value || 0),
      max_attempts: Number(f.max_attempts.value || 3),
      extract: parseExtractRules(f.rules.value),
    };
    const kind = f.kind.value;
    if (kind === "once") {
      const job = await api("/jobs", { method: "POST", body: spec });
      msg.textContent = `queued ${job.id.slice(0, 8)}`;
    } else {
      const c = f.cadence.value.trim();
      if (!c) throw new Error("cadence is required for a schedule");
      const name = f.sched_name.value.trim() || `${new URL(spec.url).hostname} ${c}`;
      const body = { name, spec, ...(kind === "interval" ? { interval_s: Number(c) } : { cron: c }) };
      const s = await api("/schedules", { method: "POST", body });
      msg.textContent = `schedule "${s.name}" created`;
    }
    msg.classList.add("ok");
    f.url.value = "";
    refresh();
  } catch (e) {
    msg.textContent = e.message;
    msg.classList.add("err");
  }
}

// ------------------------------------------------------------------- polling
async function refresh() {
  if (state.inflight) return;
  state.inflight = true;
  try {
    const q = buildJobsQuery({ status: state.status, q: state.q, limit: PAGE, offset: state.offset });
    const [health, stats, ts, workers, jobs, scheds] = await Promise.all([
      api("/healthz"), api("/stats"), api("/stats/timeseries?minutes=60"),
      api("/workers"), api(`/jobs${q}`), api("/schedules"),
    ]);
    $("version").textContent = `v${health.version}`;
    renderKpis(stats, workers);
    renderThroughput(ts);
    renderWorkers(workers);
    renderJobs(jobs);
    renderSchedules(scheds);
    $("conn").className = "conn conn-ok";
    $("conn").textContent = "connected";
    $("updated").textContent = `updated ${new Date().toLocaleTimeString()}`;
  } catch (e) {
    $("conn").className = "conn conn-down";
    $("conn").textContent = "API unreachable";
    $("conn").title = e.message;
  } finally {
    state.inflight = false;
  }
}

function schedule() {
  clearInterval(state.timer);
  state.timer = state.every > 0 ? setInterval(() => { if (!document.hidden) refresh(); }, state.every) : null;
}

function init() {
  const sf = $("status-filter");
  STATUSES.forEach((s) => sf.append(el("option", { value: s }, s)));
  sf.addEventListener("change", () => { state.status = sf.value; state.offset = 0; refresh(); });
  let t;
  $("search").addEventListener("input", (e) => {
    clearTimeout(t);
    t = setTimeout(() => { state.q = e.target.value; state.offset = 0; refresh(); }, 250);
  });
  $("prev").addEventListener("click", () => { state.offset = Math.max(0, state.offset - PAGE); refresh(); });
  $("next").addEventListener("click", () => { state.offset += PAGE; refresh(); });
  $("refresh-every").addEventListener("change", (e) => { state.every = Number(e.target.value); schedule(); });
  $("d-close").addEventListener("click", () => $("detail").close());
  const form = $("new-job");
  form.addEventListener("submit", submitForm);
  const kind = form.elements.namedItem("kind");
  kind.addEventListener("change", () => {
    document.querySelectorAll(".sched-field").forEach((n) => { n.hidden = kind.value === "once"; });
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
  refresh();
  schedule();
}

init();
