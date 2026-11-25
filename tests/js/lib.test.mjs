// Unit tests for the dashboard's pure helpers: `node --test tests/js/`
import test from "node:test";
import assert from "node:assert/strict";
import {
  buildJobsQuery, cadence, errorMessage, formatDuration, formatNumber, parseExtractRules,
  parseMetrics, relativeTime, sparklinePath, statusClass, successRate, truncate,
} from "../../scrapeplatform/dashboard/lib.js";

test("formatNumber", () => {
  assert.equal(formatNumber(1234567), "1,234,567");
  assert.equal(formatNumber(0), "0");
  assert.equal(formatNumber(null), "–");
  assert.equal(formatNumber(NaN), "–");
});

test("formatDuration covers each unit", () => {
  assert.equal(formatDuration(850.4), "850 ms");
  assert.equal(formatDuration(1234), "1.2 s");
  assert.equal(formatDuration(42_000), "42 s");
  assert.equal(formatDuration(185_000), "3m 05s");
  assert.equal(formatDuration(7_800_000), "2h 10m");
  assert.equal(formatDuration(-5), "0 ms");
  assert.equal(formatDuration(null), "–");
});

test("relativeTime past, future, invalid", () => {
  const now = Date.parse("2026-01-01T12:00:00Z");
  assert.equal(relativeTime("2026-01-01T12:00:00Z", now), "just now");
  assert.equal(relativeTime("2026-01-01T11:59:48Z", now), "12s ago");
  assert.equal(relativeTime("2026-01-01T12:03:00Z", now), "in 3m");
  assert.equal(relativeTime("2026-01-01T10:00:00Z", now), "2h ago");
  assert.equal(relativeTime("2025-12-28T12:00:00Z", now), "4d ago");
  assert.equal(relativeTime("garbage", now), "–");
  assert.equal(relativeTime(null, now), "–");
});

test("statusClass only whitelists known statuses", () => {
  assert.equal(statusClass("failed"), "badge badge-failed");
  assert.equal(statusClass('x" onclick="y'), "badge");
});

test("successRate", () => {
  assert.equal(successRate({ succeeded: 3, failed: 1 }), 75);
  assert.equal(successRate({ succeeded: 0, failed: 0 }), null);
  assert.equal(successRate(null), null);
});

test("buildJobsQuery drops empties, clamps and validates", () => {
  assert.equal(buildJobsQuery({}), "?limit=25&offset=0");
  assert.equal(buildJobsQuery({ status: "failed", q: "  shop & co ", limit: 9999, offset: -3 }),
    "?status=failed&q=shop+%26+co&limit=500&offset=0");
  assert.throws(() => buildJobsQuery({ status: "bogus" }), /unknown status/);
  assert.equal(new URLSearchParams(buildJobsQuery({ q: "x".repeat(300) })).get("q").length, 200);
});

test("parseExtractRules: text, attr, many, comments", () => {
  const rules = parseExtractRules("# heading\ntitle = h1\n\nlinks[] = a.item @href\nprice = .p > span");
  assert.deepEqual(rules, [
    { name: "title", selector: "h1", attr: null, many: false },
    { name: "links", selector: "a.item", attr: "href", many: true },
    { name: "price", selector: ".p > span", attr: null, many: false },
  ]);
  assert.deepEqual(parseExtractRules(""), []);
});

test("parseExtractRules rejects bad input with line numbers", () => {
  assert.throws(() => parseExtractRules("no equals sign"), /line 1/);
  assert.throws(() => parseExtractRules("ok = a\n9bad = b"), /line 2: bad name/);
  assert.throws(() => parseExtractRules("a = x\na = y"), /duplicate/);
  assert.throws(() => parseExtractRules("a = @href"), /empty selector|line 1/);
});

test("parseMetrics reads labelled gauges and skips comments", () => {
  const m = parseMetrics('# HELP x\n# TYPE x gauge\nscrape_jobs{status="queued"} 4\nscrape_results_total 10\nweird line\n');
  assert.equal(m['scrape_jobs{status="queued"}'], 4);
  assert.equal(m.scrape_results_total, 10);
  assert.equal(Object.keys(m).length, 2);
});

test("sparklinePath geometry", () => {
  assert.equal(sparklinePath([], 100, 50), "");
  assert.equal(sparklinePath([0, 0], 100, 50, 0), "M0.0,50.0 L100.0,50.0");
  assert.equal(sparklinePath([0, 10], 100, 50, 0), "M0.0,50.0 L100.0,0.0");
  assert.equal(sparklinePath([5], 100, 50, 0), "M0.0,0.0");
  assert.equal(sparklinePath([NaN, 2], 10, 10, 0), "M0.0,10.0 L10.0,0.0");
});

test("truncate", () => {
  assert.equal(truncate("hello", 10), "hello");
  assert.equal(truncate("hello world", 6), "hello…");
  assert.equal(truncate(null, 3), "");
});

test("cadence labels", () => {
  assert.equal(cadence({ cron: "0 9 * * *" }), "cron 0 9 * * *");
  assert.equal(cadence({ interval_s: 7200 }), "every 2h");
  assert.equal(cadence({ interval_s: 300 }), "every 5m");
  assert.equal(cadence({ interval_s: 45 }), "every 45s");
});

test("errorMessage handles FastAPI shapes", () => {
  assert.equal(errorMessage(422, { detail: [{ loc: ["body", "url"], msg: "invalid url" }] }), "url: invalid url");
  assert.equal(errorMessage(409, { detail: { error: "duplicate", existing_id: "abc" } }), "duplicate (abc)");
  assert.equal(errorMessage(404, { detail: "job not found" }), "job not found");
  assert.equal(errorMessage(500, "oops"), "HTTP 500");
});
