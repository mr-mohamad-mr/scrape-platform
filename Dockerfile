FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY pyproject.toml README.md ./
COPY scrapeplatform ./scrapeplatform
COPY demo ./demo
RUN pip install . && useradd -m app && mkdir /data && chown app /data
USER app
ENV SCRAPE_DB=/data/scrape.db
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request as u; u.urlopen('http://localhost:8000/healthz')" || exit 1
ENTRYPOINT ["python", "-m", "scrapeplatform.cli"]
CMD ["api"]
