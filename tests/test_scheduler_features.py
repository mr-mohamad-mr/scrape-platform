from datetime import datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from scrapeplatform.api import create_app
from scrapeplatform.backoff import BackoffPolicy
from scrapeplatform.fetcher import HttpxFetcher
from scrapeplatform.models import ExtractRule, JobSpec, JobStatus
from scrapeplatform.ratelimit import DomainRateLimiter
from scrapeplatform.robots import RobotsCache
from scrapeplatform.scheduler import CronError, CronExpr, ScheduleCreate, ScheduleExistsError, Scheduler
from scrapeplatform.worker import Worker

NO_WAIT = BackoffPolicy(base_s=0, cap_s=0, jitter=False)
UTC = timezone.utc


def fx(handler):
    return HttpxFetcher(transport=httpx.MockTransport(handler))


# ------------------------------------------------------------------- cron
def d(*a): return datetime(*a, tzinfo=UTC)


def test_cron_basic():
    c = CronExpr.parse("*/15 * * * *")
    assert c.next_after(d(2026, 1, 1, 10, 7)) == d(2026, 1, 1, 10, 15)
    assert c.next_after(d(2026, 1, 1, 10, 45)) == d(2026, 1, 1, 11, 0)


def test_cron_daily_and_rollover():
    c = CronExpr.parse("30 9 * * *")
    assert c.next_after(d(2026, 1, 1, 9, 30)) == d(2026, 1, 2, 9, 30)
    assert c.next_after(d(2026, 12, 31, 23, 59)) == d(2027, 1, 1, 9, 30)


def test_cron_weekday_ranges_lists():
    c = CronExpr.parse("0 8 * * 1-5")      # weekdays; 2026-01-03 is Saturday
    assert c.next_after(d(2026, 1, 2, 9, 0)) == d(2026, 1, 5, 8, 0)
    assert CronExpr.parse("0 0 * * 0").next_after(d(2026, 1, 1, 0, 0)) == d(2026, 1, 4, 0, 0)  # Sunday
    assert CronExpr.parse("0 0 * * 7").next_after(d(2026, 1, 1, 0, 0)) == d(2026, 1, 4, 0, 0)
    assert CronExpr.parse("5,35 * * * *").next_after(d(2026, 1, 1, 0, 6)) == d(2026, 1, 1, 0, 35)


def test_cron_day_of_month_and_month_and_dom_or_dow():
    assert CronExpr.parse("0 0 1 3 *").next_after(d(2026, 1, 1)) == d(2026, 3, 1)
    assert CronExpr.parse("0 0 29 2 *").next_after(d(2026, 1, 1)) == d(2028, 2, 29)  # leap year
    both = CronExpr.parse("0 0 13 * 5")     # 13th OR Friday (standard cron)
    assert both.next_after(d(2026, 1, 1, 12)) == d(2026, 1, 2)  # Friday 2 Jan


@pytest.mark.parametrize("bad", ["* * * *", "60 * * * *", "* 24 * * *", "*/0 * * * *", "a b c d e", "0 0 31 2 *x"])
def test_cron_invalid(bad):
    with pytest.raises(CronError):
        CronExpr.parse(bad)


def test_cron_impossible_date_raises():
    with pytest.raises(CronError):
        CronExpr.parse("0 0 31 2 *").next_after(d(2026, 1, 1))


# -------------------------------------------------------------- scheduler
def mk(store, **kw):
    return ScheduleCreate(name=kw.pop("name", "s1"), spec=JobSpec(url="https://s.test/"), **kw)


def test_schedule_validation():
    with pytest.raises(ValidationError):
        mk(None)
    with pytest.raises(ValidationError):
        mk(None, interval_s=5, cron="* * * * *")
    with pytest.raises(ValidationError):
        mk(None, cron="bogus")


def test_interval_schedule_ticks(store, clock):
    sch = Scheduler(store)
    s = sch.create(mk(store, interval_s=60))
    assert sch.tick() == 1                      # runs immediately on creation
    assert sch.tick() == 0                      # not due again yet
    job = store.list_jobs()[0]
    assert job.spec.dedup_key == f"schedule:{s.id}" and "schedule:s1" in job.spec.tags
    store.get(job.id)
    clock.advance(61)
    assert sch.tick() == 0                      # previous run still queued -> skipped, not stacked
    got = sch.get(s.id)
    assert got.run_count == 1 and got.skipped == 1


def test_interval_runs_again_after_previous_completes(store, clock):
    sch = Scheduler(store)
    s = sch.create(mk(store, interval_s=60))
    sch.tick()
    lease = store.lease("w", 1)[0]
    store.cancel(lease.job.id)
    clock.advance(60)
    assert sch.tick() == 1
    assert sch.get(s.id).run_count == 2


def test_cron_schedule_waits_for_due_time(store, clock):
    sch = Scheduler(store)                      # clock starts 2026-01-01 00:00 UTC
    s = sch.create(mk(store, cron="30 12 * * *"))
    assert s.next_run_at == d(2026, 1, 1, 12, 30)
    assert sch.tick() == 0
    clock.advance(12.5 * 3600)
    assert sch.tick() == 1
    assert sch.get(s.id).next_run_at == d(2026, 1, 2, 12, 30)


def test_missed_runs_do_not_storm(store, clock):
    sch = Scheduler(store)
    s = sch.create(mk(store, interval_s=10))
    sch.tick()
    store.cancel(store.list_jobs()[0].id)
    clock.advance(10_000)                       # scheduler was down for ages
    assert sch.tick() == 1                      # exactly one catch-up run
    assert sch.tick() == 0
    assert sch.get(s.id).next_run_at > clock()


def test_two_schedulers_do_not_double_enqueue(store, clock):
    a, b = Scheduler(store), Scheduler(store)
    a.create(mk(store, interval_s=60))
    assert a.tick() + b.tick() == 1


def test_pause_resume_delete_and_duplicate_name(store, clock):
    sch = Scheduler(store)
    s = sch.create(mk(store, interval_s=60))
    with pytest.raises(ScheduleExistsError):
        sch.create(mk(store, interval_s=5))
    sch.set_enabled(s.id, False)
    assert sch.tick() == 0 and sch.get(s.id).enabled is False
    clock.advance(1000)
    sch.set_enabled(s.id, True)
    assert sch.tick() == 0                      # resume does not fire instantly
    clock.advance(61)
    assert sch.tick() == 1
    assert sch.delete(s.id) and not sch.delete(s.id)
    assert sch.set_enabled("nope", True) is None


# ---------------------------------------------------- worker integration
async def test_worker_extracts_into_result_meta(store):
    html = '<h1>Shop</h1><a class="p" href="/1">One</a><a class="p" href="/2">Two</a>'
    jid = store.enqueue(JobSpec(url="https://s.test/", extract=[
        ExtractRule(name="title", selector="h1"),
        ExtractRule(name="links", selector="a.p", attr="href", many=True)])).id
    await Worker(store, fx(lambda r: httpx.Response(200, text=html)), backoff=NO_WAIT).run_until_idle()
    assert store.get_result(jid).meta["extracted"] == {"title": "Shop", "links": ["/1", "/2"]}


async def test_worker_robots_blocks_without_retry_and_allows(store):
    def handler(req):
        if req.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nDisallow: /secret\n")
        return httpx.Response(200, text="ok")

    f = fx(handler)
    bad = store.enqueue(JobSpec(url="https://s.test/secret")).id
    good = store.enqueue(JobSpec(url="https://s.test/open")).id
    await Worker(store, f, robots=RobotsCache(f), backoff=NO_WAIT).run_until_idle()
    assert store.get(bad).status == JobStatus.FAILED and store.get(bad).attempts == 1
    assert "robots" in store.get(bad).last_error
    assert store.get(good).status == JobStatus.SUCCEEDED


async def test_worker_applies_rate_limit_per_domain(store):
    slept = []

    async def sleep(s):
        slept.append(round(s, 3))

    t = [0.0]
    rl = DomainRateLimiter(1, 1, clock=lambda: t[0], sleep=sleep)
    for i in range(3):
        store.enqueue(JobSpec(url=f"https://one.test/{i}"))
    store.enqueue(JobSpec(url="https://two.test/x"))
    await Worker(store, fx(lambda r: httpx.Response(200, text="ok")), limiter=rl, concurrency=1,
                 backoff=NO_WAIT).run_until_idle()
    assert sorted(slept) == [1.0, 2.0]


async def test_worker_records_proxy_in_result_meta(store):
    from scrapeplatform.proxy import ProxyPool
    f = HttpxFetcher(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="ok")),
                     proxies=ProxyPool(["http://p1"]))
    jid = store.enqueue(JobSpec(url="https://s.test/")).id
    await Worker(store, f, backoff=NO_WAIT).run_until_idle()
    assert store.get_result(jid).meta["proxy"] == "http://p1"


# -------------------------------------------------------------------- API
def test_api_schedules_and_metrics(store):
    c = TestClient(create_app(store))
    body = {"name": "nightly", "spec": {"url": "https://s.test/"}, "cron": "0 3 * * *"}
    r = c.post("/schedules", json=body)
    assert r.status_code == 201
    sid = r.json()["id"]
    assert c.post("/schedules", json=body).status_code == 409
    assert c.post("/schedules", json={**body, "name": "x", "cron": "nope"}).status_code == 422
    assert c.post("/schedules", json={"name": "y", "spec": {"url": "https://s.test/"}}).status_code == 422
    assert [s["name"] for s in c.get("/schedules").json()] == ["nightly"]
    assert c.get(f"/schedules/{sid}").json()["cron"] == "0 3 * * *"
    assert c.post(f"/schedules/{sid}/pause").json()["enabled"] is False
    assert c.post(f"/schedules/{sid}/resume").json()["enabled"] is True
    assert c.post(f"/schedules/{sid}/explode").status_code == 404
    assert c.post("/schedules/nope/pause").status_code == 404
    m = c.get("/metrics")
    assert m.status_code == 200 and m.headers["content-type"].startswith("text/plain")
    assert 'scrape_schedules{state="enabled"} 1' in m.text
    assert 'scrape_jobs{status="queued"} 0' in m.text
    assert c.delete(f"/schedules/{sid}").status_code == 204
    assert c.delete(f"/schedules/{sid}").status_code == 404
    assert c.get(f"/schedules/{sid}").status_code == 404


def test_api_rejects_bad_extract_selector_and_accepts_good(store):
    c = TestClient(create_app(store))
    bad = {"url": "https://s.test/", "extract": [{"name": "x", "selector": "a >"}]}
    assert c.post("/jobs", json=bad).status_code == 422
    ok = {"url": "https://s.test/", "extract": [{"name": "x", "selector": "a > b"}]}
    r = c.post("/jobs", json=ok)
    assert r.status_code == 201 and r.json()["spec"]["extract"][0]["name"] == "x"
