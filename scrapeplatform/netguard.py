"""Outbound URL guard against server-side request forgery (SSRF).

A scraping platform fetches URLs that API clients choose, so every fetch is a
trust boundary: without a guard, ``POST /jobs {"url": "http://169.254.169.254/"}``
turns the workers into a proxy into the cluster's private network.

``UrlGuard`` is checked on *every* request hop (the fetcher installs it as an
httpx request hook, so redirects are re-checked too):

* only ``http``/``https`` schemes and ports from an allowlist;
* the host is resolved and **all** addresses must be public unicast; loopback,
  private, link-local (cloud metadata), CGNAT, multicast, reserved and
  unspecified ranges are refused, for IPv4, IPv6 and IPv4-mapped IPv6;
* hosts named in ``allowed_hosts`` skip the address check (used for the
  docker-compose demo site, which lives on a private bridge network).

Known gap (documented in docs/adr/0003): the address is checked before httpx
connects and resolves again, so a DNS-rebinding attacker with a very short TTL
could still race the check. Deployments that scrape fully untrusted input
should also run workers behind an egress proxy or firewall.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable, Iterable
from urllib.parse import urlsplit

Resolver = Callable[[str, int], Awaitable[list[str]]]

DEFAULT_PORTS = frozenset({80, 443, 8000, 8080, 8443})


class BlockedUrlError(Exception):
    """The URL points somewhere workers must not go. Never retryable."""


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({info[4][0] for info in infos})


def is_public_address(addr: str) -> bool:
    """True only for globally routable unicast addresses."""
    ip = ipaddress.ip_address(addr.split("%", 1)[0])  # drop IPv6 zone id
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
            or ip.is_reserved or ip.is_unspecified):
        return False
    if isinstance(ip, ipaddress.IPv4Address) and ip in ipaddress.ip_network("100.64.0.0/10"):
        return False  # carrier-grade NAT, not covered by is_private on older Pythons
    return ip.is_global


class UrlGuard:
    def __init__(self, *, allowed_hosts: Iterable[str] = (), allow_private: bool = False,
                 allowed_ports: Iterable[int] = DEFAULT_PORTS, resolver: Resolver = system_resolver):
        self.allowed_hosts = frozenset(h.strip().lower() for h in allowed_hosts if h.strip())
        self.allow_private = allow_private
        self.allowed_ports = frozenset(allowed_ports)
        self._resolve = resolver

    async def check(self, url: str) -> None:
        """Raise ``BlockedUrlError`` unless ``url`` is safe to fetch."""
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in ("http", "https"):
            raise BlockedUrlError(f"scheme {scheme!r} not allowed")
        host = (parts.hostname or "").lower()
        if not host:
            raise BlockedUrlError("URL has no host")
        try:
            port = parts.port or (443 if scheme == "https" else 80)
        except ValueError as exc:
            raise BlockedUrlError("invalid port") from exc
        if host in self.allowed_hosts:
            return
        if port not in self.allowed_ports:
            raise BlockedUrlError(f"port {port} not allowed")
        if self.allow_private:
            return
        try:
            ipaddress.ip_address(host)
            addrs = [host]
        except ValueError:
            try:
                addrs = await self._resolve(host, port)
            except OSError as exc:
                raise BlockedUrlError(f"cannot resolve {host}") from exc
        if not addrs:
            raise BlockedUrlError(f"cannot resolve {host}")
        bad = [a for a in addrs if not is_public_address(a)]
        if bad:
            raise BlockedUrlError(f"{host} resolves to a non-public address")

    @classmethod
    def from_env(cls, environ: dict[str, str]) -> "UrlGuard":
        """Build from ``SCRAPE_ALLOWED_HOSTS`` / ``SCRAPE_ALLOWED_PORTS`` (comma lists)
        and ``SCRAPE_ALLOW_PRIVATE`` (1/true)."""
        hosts = environ.get("SCRAPE_ALLOWED_HOSTS", "").split(",")
        allow_private = environ.get("SCRAPE_ALLOW_PRIVATE", "").strip().lower() in ("1", "true", "yes")
        ports = environ.get("SCRAPE_ALLOWED_PORTS", "").strip()
        allowed_ports = {int(p) for p in ports.split(",") if p.strip()} if ports else DEFAULT_PORTS
        return cls(allowed_hosts=hosts, allow_private=allow_private, allowed_ports=allowed_ports)
