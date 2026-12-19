"""SSRF guard: scheme/port/address policy, redirect re-checks, worker outcome."""
import httpx
import pytest

from scrapeplatform.fetcher import FetchError, HttpxFetcher
from scrapeplatform.models import JobSpec, JobStatus
from scrapeplatform.netguard import BlockedUrlError, UrlGuard, is_public_address
from scrapeplatform.worker import Worker
from scrapeplatform.backoff import BackoffPolicy

NO_WAIT = BackoffPolicy(base_s=0, cap_s=0, jitter=False)


def fake_resolver(table):
    async def resolve(host, port):
        if host not in table:
            raise OSError("NXDOMAIN")
        return table[host]
    return resolve


@pytest.mark.parametrize("addr", [
    "127.0.0.1", "10.1.2.3", "172.16.0.9", "192.168.1.1", "169.254.169.254", "100.64.0.1",
    "0.0.0.0", "224.0.0.1", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "::ffff:169.254.169.254",
])
def test_non_public_addresses_rejected(addr):
    assert not is_public_address(addr)


@pytest.mark.parametrize("addr", ["93.184.216.34", "1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses_allowed(addr):
    assert is_public_address(addr)


async def test_metadata_ip_literal_blocked():
    with pytest.raises(BlockedUrlError):
        await UrlGuard(resolver=fake_resolver({})).check("http://169.254.169.254/latest/meta-data/")


async def test_hostname_resolving_to_private_blocked_even_if_one_record_is_public():
    g = UrlGuard(resolver=fake_resolver({"mixed.test": ["93.184.216.34", "10.0.0.5"]}))
    with pytest.raises(BlockedUrlError, match="non-public"):
        await g.check("https://mixed.test/")


async def test_public_host_passes_and_unresolvable_is_blocked():
    g = UrlGuard(resolver=fake_resolver({"ok.test": ["93.184.216.34"]}))
    await g.check("https://ok.test/page")
    with pytest.raises(BlockedUrlError, match="resolve"):
        await g.check("https://nope.test/")


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://ok.test/", "gopher://ok.test/", "http:///nohost"])
async def test_bad_schemes_and_hosts(url):
    with pytest.raises(BlockedUrlError):
        await UrlGuard(resolver=fake_resolver({"ok.test": ["93.184.216.34"]})).check(url)


async def test_port_allowlist():
    g = UrlGuard(resolver=fake_resolver({"ok.test": ["93.184.216.34"]}))
    with pytest.raises(BlockedUrlError, match="port 6379"):
        await g.check("http://ok.test:6379/")
    await g.check("http://ok.test:8080/")


async def test_allowlisted_host_and_allow_private():
    await UrlGuard(allowed_hosts=["demo-site"], resolver=fake_resolver({})).check("http://demo-site:9000/")
    await UrlGuard(allow_private=True, resolver=fake_resolver({})).check("http://10.0.0.1/")


def test_from_env():
    g = UrlGuard.from_env({"SCRAPE_ALLOWED_HOSTS": "a, b ,", "SCRAPE_ALLOW_PRIVATE": "true",
                           "SCRAPE_ALLOWED_PORTS": "80,9000"})
    assert g.allowed_hosts == {"a", "b"} and g.allow_private and g.allowed_ports == {80, 9000}
    assert not UrlGuard.from_env({}).allow_private


async def test_redirect_into_private_network_is_blocked_and_permanent():
    def handler(req: httpx.Request):
        if req.url.host == "ok.test":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8000/admin"})
        return httpx.Response(200, text="internal secret")

    guard = UrlGuard(resolver=fake_resolver({"ok.test": ["93.184.216.34"]}))
    f = HttpxFetcher(transport=httpx.MockTransport(handler), guard=guard)
    with pytest.raises(FetchError) as ei:
        await f.fetch(JobSpec(url="https://ok.test/"))
    assert ei.value.retryable is False and "blocked" in str(ei.value)


async def test_worker_dead_letters_blocked_job_without_retrying(store):
    hits = []

    def handler(req):
        hits.append(req.url)
        return httpx.Response(200)

    guard = UrlGuard(resolver=fake_resolver({}))
    job = store.enqueue(JobSpec(url="http://10.0.0.7/", max_attempts=5))
    w = Worker(store, HttpxFetcher(transport=httpx.MockTransport(handler), guard=guard), backoff=NO_WAIT)
    stats = await w.run_until_idle()
    j = store.get(job.id)
    assert hits == [] and stats.failed == 1 and stats.retried == 0
    assert j.status is JobStatus.FAILED and j.attempts == 1 and "blocked" in j.last_error
