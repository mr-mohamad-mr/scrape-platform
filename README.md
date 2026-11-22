# scrape-platform

A distributed web scraping platform: durable job queue, parallel async workers, retries with backoff, results API — with scheduling, proxy rotation, a monitoring dashboard and Docker on the way.

> Work in progress (stage 1 of 4). See `docs/ARCHITECTURE.md` and `PROJECT_LOG.md`.

## Quick start

```bash
pip install -e ".[dev]"
python -m pytest -q                                   # run the test suite
python -m scrapeplatform.cli api --db scrape.db       # API on :8000
python -m scrapeplatform.cli worker --db scrape.db --concurrency 8
curl -X POST localhost:8000/jobs -H 'content-type: application/json' -d '{"url":"https://example.com"}'
```

## Author

Mamad Mirza — full-stack developer based in London, UK. GitHub [mr-mohamad-mr](https://github.com/mr-mohamad-mr).

MIT licence.
