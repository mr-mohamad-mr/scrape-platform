"""Tiny local target site for demos: a book catalogue plus a flaky and a 404 page.
Standard library only. Run: python demo/site.py --port 9000
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BOOKS = [("Async Python in Practice", "29.99"), ("Queues, Leases and Fencing", "34.50"),
         ("SQLite at Scale", "24.00"), ("Polite Crawling", "19.95"), ("Backoff and Jitter", "22.10")]


def page(path: str) -> tuple[int, str]:
    if path == "/":
        links = "".join(f'<li><a class="book" href="/book/{i}">{t}</a></li>' for i, (t, _) in enumerate(BOOKS))
        return 200, f"<html><head><title>Demo Shop</title></head><body><h1>Catalogue</h1><ul>{links}</ul></body></html>"
    if path.startswith("/book/"):
        try:
            t, p = BOOKS[int(path.rsplit("/", 1)[1])]
        except (ValueError, IndexError):
            return 404, "<h1>not found</h1>"
        return 200, (f"<html><head><title>{t}</title></head><body><h1 class='title'>{t}</h1>"
                     f"<span class='price'>£{p}</span></body></html>")
    if path == "/robots.txt":
        return 200, "User-agent: *\nDisallow: /private\n"
    return 404, "<h1>not found</h1>"


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        code, body = page(self.path.split("?")[0])
        data = body.encode()
        self.send_response(code)
        self.send_header("content-type", "text/plain" if self.path == "/robots.txt" else "text/html; charset=utf-8")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a) -> None:  # quiet
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=9000)
    a = ap.parse_args()
    ThreadingHTTPServer((a.host, a.port), Handler).serve_forever()
