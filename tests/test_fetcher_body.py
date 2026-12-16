"""HttpxFetcher body handling: size cap, declared charsets, undecodable bytes."""
import httpx
import pytest

from scrapeplatform.fetcher import HttpxFetcher
from scrapeplatform.models import JobSpec


def _fetcher(handler, **kw):
    return HttpxFetcher(transport=httpx.MockTransport(handler), **kw)


@pytest.mark.asyncio
async def test_body_truncated_to_max_body_bytes():
    f = _fetcher(lambda r: httpx.Response(200, content=b"x" * 100), max_body_bytes=10)
    res = await f.fetch(JobSpec(url="http://a.example/"))
    assert res.body == "x" * 10
    await f.aclose()


@pytest.mark.asyncio
async def test_declared_charset_is_honoured():
    payload = "caf\u00e9".encode("latin-1")
    f = _fetcher(lambda r: httpx.Response(200, content=payload,
                                          headers={"content-type": "text/html; charset=latin-1"}))
    res = await f.fetch(JobSpec(url="http://a.example/"))
    assert res.body == "caf\u00e9"
    await f.aclose()


@pytest.mark.asyncio
async def test_unknown_charset_falls_back_instead_of_raising():
    f = _fetcher(lambda r: httpx.Response(200, content=b"ok",
                                          headers={"content-type": "text/html; charset=bogus-enc"}))
    res = await f.fetch(JobSpec(url="http://a.example/"))
    assert res.body == "ok"
    await f.aclose()


@pytest.mark.asyncio
async def test_invalid_utf8_is_replaced_not_fatal():
    f = _fetcher(lambda r: httpx.Response(200, content=b"a\xffb"))
    res = await f.fetch(JobSpec(url="http://a.example/"))
    assert res.body == "a\ufffdb"
    await f.aclose()
