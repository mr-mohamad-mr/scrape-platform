"""Property-based tests (Hypothesis) for the pure policy functions."""
import ipaddress
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

from hypothesis import given, settings, strategies as st

from scrapeplatform.backoff import BackoffPolicy, parse_retry_after
from scrapeplatform.netguard import is_public_address

NOW = datetime(2026, 6, 1, tzinfo=timezone.utc)
FAST = settings(max_examples=300, deadline=None)


@FAST
@given(base=st.floats(0.01, 60), cap=st.floats(0.01, 3600), attempt=st.integers(1, 5000),
       seed=st.integers(0, 2**32))
def test_backoff_delay_is_bounded(base, cap, attempt, seed):
    import random
    p = BackoffPolicy(base_s=base, cap_s=cap)
    ceiling = BackoffPolicy(base_s=base, cap_s=cap, jitter=False).delay(attempt)
    d = p.delay(attempt, rng=random.Random(seed))
    assert 0 <= d <= ceiling <= cap


@FAST
@given(base=st.floats(0.01, 60), cap=st.floats(0.01, 3600), attempt=st.integers(1, 2000))
def test_backoff_ceiling_is_monotonic(base, cap, attempt):
    p = BackoffPolicy(base_s=base, cap_s=cap, jitter=False)
    assert p.delay(attempt) <= p.delay(attempt + 1)


@FAST
@given(st.integers(0, 10**9))
def test_retry_after_seconds_roundtrip(n):
    assert parse_retry_after(str(n), now=NOW) == float(n)


@FAST
@given(st.integers(0, 10**7))
def test_retry_after_http_date_roundtrip(seconds):
    when = NOW + timedelta(seconds=seconds)
    assert parse_retry_after(format_datetime(when, usegmt=True), now=NOW) == float(seconds)


@FAST
@given(st.text(max_size=40))
def test_retry_after_never_negative_or_crashes(value):
    r = parse_retry_after(value, now=NOW)
    assert r is None or r >= 0


PRIVATE_V4 = ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
              "169.254.0.0/16", "100.64.0.0/10", "0.0.0.0/8"]


@FAST
@given(net=st.sampled_from(PRIVATE_V4), offset=st.integers(0, 2**24), mapped=st.booleans())
def test_every_private_ipv4_is_refused_including_ipv4_mapped(net, offset, mapped):
    n = ipaddress.ip_network(net)
    ip = n.network_address + (offset % n.num_addresses)
    addr = f"::ffff:{ip}" if mapped else str(ip)
    assert not is_public_address(addr)


@FAST
@given(st.ip_addresses(v=4))
def test_ipv4_verdict_matches_stdlib_global_flag(ip):
    # Oracle: the guard is at least as strict as ipaddress' own notion of global.
    if is_public_address(str(ip)):
        assert ip.is_global and not ip.is_multicast
