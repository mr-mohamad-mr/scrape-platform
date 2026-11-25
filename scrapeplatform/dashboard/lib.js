// Pure helpers for the dashboard. No DOM access here, so they run (and are
// tested) under plain Node: `node --test dashboard_tests/`.

export const STATUSES = ["queued", "running", "succeeded", "failed", "cancelled"];

/** 1234 -> "1,234"; null/undefined -> "–". */
export function formatNumber(n) {
  if (n === null || n === undefined || Number.isNaN(n)) return "–";
  return Number(n).toLocaleString("en-US");
}

/** Milliseconds -> compact human string: 850 ms, 1.2 s, 3m 05s, 2h 10m. */
export function formatDuration(ms) {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return "–";
  if (ms < 0) ms = 0;
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s < 10 ? s.toFixed(1) : Math.round(s)} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${String(Math.floor(s % 60)).padStart(2, "0")}s`;
  const h = Math.floor(m / 60);
  return `${h}h ${String(m % 60).padStart(2, "0")}m`;
}

/** ISO timestamp relative to `nowMs`: "just now", "12s ago", "in 3m", "2h ago", "4d ago". */
export function relativeTime(iso, nowMs = Date.now()) {
  if (!iso) return "–";
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return "–";
  const diff = Math.round((nowMs - t) / 1000);
  const abs = Math.abs(diff);
  if (abs < 2) return "just now";
  let v;
  if (abs < 60) v = `${abs}s`;
  else if (abs < 3600) v = `${Math.floor(abs / 60)}m`;
  else if (abs < 86400) v = `${Math.floor(abs / 3600)}h`;
  else v = `${Math.floor(abs / 86400)}d`;
  return diff >= 0 ? `${v} ago` : `in ${v}`;
}

/** CSS class for a job status badge; unknown values map to a neutral badge. */
export function statusClass(status) {
  return STATUSES.includes(status) ? `badge badge-${status}` : "badge";
}

/** Share of finished jobs that succeeded, as 0..100 (null when nothing finished). */
export function successRate(byStatus) {
  if (!byStatus) return null;
  const ok = byStatus.succeeded || 0;
  const bad = byStatus.failed || 0;
  return ok + bad === 0 ? null : (100 * ok) / (ok + bad);
}

/** Query string for GET /jobs. Empty values are dropped; limit clamped to 1..500. */
export function buildJobsQuery({ status = "", q = "", limit = 25, offset = 0 } = {}) {
  const p = new URLSearchParams();
  if (status) {
    if (!STATUSES.includes(status)) throw new Error(`unknown status: ${status}`);
    p.set("status", status);
  }
  const term = String(q).trim();
  if (term) p.set("q", term.slice(0, 200));
  p.set("limit", String(Math.min(500, Math.max(1, Math.floor(limit)))));
  p.set("offset", String(Math.max(0, Math.floor(offset))));
  return `?${p.toString()}`;
}

/**
 * Parse the extract-rules textarea. One rule per line:
 *   name = selector            (text of first match)
 *   name = selector @attr      (attribute of first match)
 *   name[] = selector [@attr]  (all matches)
 * Blank lines and lines starting with # are ignored.
 */
export function parseExtractRules(text) {
  const rules = [];
  const seen = new Set();
  String(text || "")
    .split("\n")
    .forEach((raw, i) => {
      const line = raw.trim();
      if (!line || line.startsWith("#")) return;
      const eq = line.indexOf("=");
      if (eq <= 0) throw new Error(`line ${i + 1}: expected "name = selector"`);
      let name = line.slice(0, eq).trim();
      let rest = line.slice(eq + 1).trim();
      const many = name.endsWith("[]");
      if (many) name = name.slice(0, -2).trim();
      if (!/^[A-Za-z_][\w-]{0,63}$/.test(name)) throw new Error(`line ${i + 1}: bad name "${name}"`);
      if (seen.has(name)) throw new Error(`line ${i + 1}: duplicate name "${name}"`);
      let attr = null;
      const at = rest.match(/(?:^|\s)@([\w:-]+)$/);
      if (at) {
        attr = at[1];
        rest = rest.slice(0, at.index).trim();
      }
      if (!rest) throw new Error(`line ${i + 1}: empty selector`);
      seen.add(name);
      rules.push({ name, selector: rest, attr, many });
    });
  return rules;
}

/** Prometheus text format -> { 'metric{label="v"}': number }. Comments skipped. */
export function parseMetrics(text) {
  const out = {};
  for (const raw of String(text || "").split("\n")) {
    const line = raw.trim();
    if (!line || line.startsWith("#")) continue;
    const m = line.match(/^([a-zA-Z_:][\w:]*(?:\{[^}]*\})?)\s+(-?[\d.eE+-]+|NaN|[+-]Inf)$/);
    if (m) out[m[1]] = Number(m[2].replace("Inf", "Infinity"));
  }
  return out;
}

/**
 * SVG path for a sparkline over `values` in a width x height box (y grows down).
 * All-zero or single-point series stay valid paths.
 */
export function sparklinePath(values, width, height, pad = 2) {
  const vs = (values || []).map((v) => (Number.isFinite(v) ? v : 0));
  if (vs.length === 0) return "";
  const max = Math.max(1, ...vs);
  const innerH = height - 2 * pad;
  const step = vs.length === 1 ? 0 : (width - 2 * pad) / (vs.length - 1);
  return vs
    .map((v, i) => {
      const x = pad + i * step;
      const y = pad + innerH - (v / max) * innerH;
      return `${i === 0 ? "M" : "L"}${x.toFixed(1)},${y.toFixed(1)}`;
    })
    .join(" ");
}

/** Truncate with an ellipsis. */
export function truncate(s, n) {
  s = String(s ?? "");
  return s.length <= n ? s : `${s.slice(0, Math.max(0, n - 1))}…`;
}

/** Schedule cadence label: "every 5m" or "cron 0 9 * * *". */
export function cadence(schedule) {
  if (schedule.cron) return `cron ${schedule.cron}`;
  const s = schedule.interval_s;
  if (s % 3600 === 0) return `every ${s / 3600}h`;
  if (s % 60 === 0) return `every ${s / 60}m`;
  return `every ${s}s`;
}

/** Human message from a FastAPI error payload (422 detail list, string or object). */
export function errorMessage(status, body) {
  const d = body && body.detail;
  if (Array.isArray(d)) {
    return d
      .map((e) => `${(e.loc || []).filter((x) => x !== "body").join(".")}: ${e.msg}`)
      .join("; ");
  }
  if (d && typeof d === "object") return d.error ? `${d.error}${d.existing_id ? ` (${d.existing_id})` : ""}` : JSON.stringify(d);
  if (typeof d === "string") return d;
  return `HTTP ${status}`;
}
