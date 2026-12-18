"""Request correlation, HTTP RED metrics and structured logging.

* ``RequestContextMiddleware`` (pure ASGI) accepts a safe ``X-Request-ID`` from the
  caller or mints one, echoes it on the response, exposes it to log records through
  a context variable, and records rate / errors / duration per route template.
* ``HttpMetrics`` keeps bounded-cardinality counters and a latency histogram and
  renders them in Prometheus text format. Labels are the route *template*
  (``/jobs/{job_id}``), the method and the status class (``2xx``), never raw URLs.
* ``configure_logging`` switches between human text and one-JSON-object-per-line
  logs (``LOG_FORMAT=json``); every record carries ``request_id`` when one is set.
"""
from __future__ import annotations

import contextvars
import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("request_id", default=None)

_SAFE_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
DEFAULT_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
UNMATCHED = "<unmatched>"

log = logging.getLogger("scrapeplatform.http")


def clean_request_id(raw: str | None) -> str:
    """Return the caller's id when it is short and log-safe, else a fresh one."""
    if raw and _SAFE_ID.match(raw):
        return raw
    return uuid.uuid4().hex


def status_class(code: int) -> str:
    return f"{code // 100}xx" if 100 <= code < 600 else "other"


class HttpMetrics:
    """Thread-safe RED metrics: requests_total and a duration histogram."""

    def __init__(self, buckets: tuple[float, ...] = DEFAULT_BUCKETS):
        self.buckets = tuple(sorted(buckets))
        self._lock = threading.Lock()
        self._count: dict[tuple[str, str, str], int] = {}
        self._hist: dict[tuple[str, str], list[int]] = {}
        self._sum: dict[tuple[str, str], float] = {}

    def observe(self, method: str, route: str, code: int, seconds: float) -> None:
        key = (method, route, status_class(code))
        hkey = (method, route)
        with self._lock:
            self._count[key] = self._count.get(key, 0) + 1
            counts = self._hist.setdefault(hkey, [0] * (len(self.buckets) + 1))
            for i, b in enumerate(self.buckets):
                if seconds <= b:
                    counts[i] += 1
            counts[-1] += 1  # +Inf
            self._sum[hkey] = self._sum.get(hkey, 0.0) + seconds

    def count(self, method: str, route: str, cls: str) -> int:
        with self._lock:
            return self._count.get((method, route, cls), 0)

    @staticmethod
    def _esc(v: str) -> str:
        return v.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    def render(self) -> list[str]:
        e = self._esc
        with self._lock:
            lines = ["# HELP scrape_http_requests_total HTTP requests by route template and status class",
                     "# TYPE scrape_http_requests_total counter"]
            for (m, r, c), n in sorted(self._count.items()):
                lines.append(f'scrape_http_requests_total{{method="{e(m)}",route="{e(r)}",status_class="{c}"}} {n}')
            lines += ["# HELP scrape_http_request_duration_seconds HTTP request latency",
                      "# TYPE scrape_http_request_duration_seconds histogram"]
            for (m, r), counts in sorted(self._hist.items()):
                lab = f'method="{e(m)}",route="{e(r)}"'
                for b, n in zip(self.buckets, counts):
                    lines.append(f'scrape_http_request_duration_seconds_bucket{{{lab},le="{b:g}"}} {n}')
                lines.append(f'scrape_http_request_duration_seconds_bucket{{{lab},le="+Inf"}} {counts[-1]}')
                lines.append(f"scrape_http_request_duration_seconds_sum{{{lab}}} {self._sum[(m, r)]:.6f}")
                lines.append(f"scrape_http_request_duration_seconds_count{{{lab}}} {counts[-1]}")
        return lines


class RequestContextMiddleware:
    """ASGI middleware: correlation id + RED metrics + one log event per request."""

    def __init__(self, app, metrics: HttpMetrics, clock=time.perf_counter):
        self.app = app
        self.metrics = metrics
        self.clock = clock

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        raw = None
        for k, v in scope.get("headers", []):
            if k == b"x-request-id":
                raw = v.decode("latin-1")
                break
        rid = clean_request_id(raw)
        token = request_id_var.set(rid)
        status_code = 500
        started = self.clock()

        async def send_wrapper(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                headers = [h for h in message.get("headers", []) if h[0].lower() != b"x-request-id"]
                headers.append((b"x-request-id", rid.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = self.clock() - started
            route = scope.get("route")
            template = getattr(route, "path", None) or UNMATCHED
            method = scope.get("method", "GET")
            self.metrics.observe(method, template, status_code, elapsed)
            level = logging.WARNING if status_code >= 500 else logging.DEBUG
            log.log(level, "http_request", extra={"event": "http_request", "method": method,
                                                  "route": template, "status": status_code,
                                                  "duration_ms": round(elapsed * 1000, 2)})
            request_id_var.reset(token)


_RESERVED = set(vars(logging.LogRecord("x", 0, "x", 0, "x", None, None))) | {"message", "asctime", "color_message"}


class RequestIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "request_id"):
            record.request_id = request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line: ts, level, logger, msg, request_id, extras, exc."""

    def format(self, record: logging.LogRecord) -> str:
        out: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname.lower(),
            "logger": record.name,
            "msg": record.getMessage(),
        }
        rid = getattr(record, "request_id", None)
        if rid:
            out["request_id"] = rid
        for k, v in vars(record).items():
            if k not in _RESERVED and k not in out and k != "request_id":
                out[k] = v
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, default=str)


def configure_logging(level: str = "INFO", fmt: str = "text") -> None:
    handler = logging.StreamHandler()
    handler._scrapeplatform = True  # type: ignore[attr-defined]
    handler.addFilter(RequestIdFilter())
    if fmt.lower() == "json":
        handler.setFormatter(JsonFormatter())
    else:
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger()
    # Replace only a handler we installed earlier; leave foreign handlers (pytest, embedders) alone.
    root.handlers[:] = [h for h in root.handlers if not getattr(h, "_scrapeplatform", False)] + [handler]
    root.setLevel(level.upper())
