# ADR-0003: Guard every outbound fetch against SSRF

## Status
Accepted

## Context
API clients choose the URLs workers fetch. Without a guard, `POST /jobs {"url": "http://169.254.169.254/"}` makes workers fetch cloud metadata or reach services on the private network, and a public URL can redirect there.

## Decision Drivers
- Safe by default: a fresh install must refuse private targets.
- Redirects must be checked, not just the first URL.
- The docker-compose demo site lives on a private bridge network and must still work.

## Considered Options
1. Validate the URL once in the API.
2. Check every request hop in the worker's HTTP client (httpx request hook), resolving the host and refusing non-public addresses.
3. Pin the resolved IP into the connection (custom transport) so the checked address is the connected address.
4. Rely on an egress proxy or firewall only.

## Decision
Option 2, with configuration:
- Schemes `http`/`https` and an allowlist of ports (`SCRAPE_ALLOWED_PORTS`, default 80, 443, 8000, 8080, 8443).
- Every resolved address must be public unicast. Loopback, private, link-local, CGNAT, multicast, reserved and unspecified ranges are refused for IPv4, IPv6 and IPv4-mapped IPv6.
- `SCRAPE_ALLOWED_HOSTS` exempts named hosts (compose sets `demo-site`); `SCRAPE_ALLOW_PRIVATE=1` turns the address check off for trusted local use.
- A blocked URL raises `BlockedUrlError`, which is non-retryable, so the job fails once instead of burning its attempts.

## Rationale
Option 1 misses redirects and DNS changes after enqueue. Option 3 is the strongest, but it means replacing httpx's connection layer and breaks TLS SNI handling unless done carefully; it is more code than this project should own now.

## Consequences
### Positive
- Metadata endpoints and private services are refused out of the box, including via redirects. Covered by unit and property-based tests.
### Negative
- Local users scraping `localhost` must set `SCRAPE_ALLOW_PRIVATE=1` or `SCRAPE_ALLOWED_HOSTS`.
### Risks
- DNS rebinding: the host is resolved for the check and again by httpx when it connects. An attacker with a very short TTL could race the two. Deployments that scrape fully untrusted input should also run workers behind an egress proxy or firewall (option 4). Option 3 is the follow-up if that becomes a requirement.
