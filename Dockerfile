# syntax=docker/dockerfile:1
# Multi-stage build: the runtime image carries the installed virtualenv and
# nothing else (no pip cache, no build tooling, no tests).
ARG PYTHON_IMAGE=python:3.12-slim

# --- build: install the package and its dependencies into /opt/venv --------
FROM ${PYTHON_IMAGE} AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_COMPILE=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
WORKDIR /src
# Manifest first so source edits don't invalidate the dependency layer.
COPY pyproject.toml README.md ./
COPY scrapeplatform ./scrapeplatform
RUN --mount=type=cache,target=/root/.cache/pip pip install .

# --- runtime ---------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
LABEL org.opencontainers.image.source="https://github.com/mr-mohamad-mr/scrape-platform" \
      org.opencontainers.image.description="Distributed web scraping platform" \
      org.opencontainers.image.licenses="MIT"
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PATH="/opt/venv/bin:$PATH" SCRAPE_DB=/data/scrape.db
RUN groupadd --system --gid 1001 app && useradd --system --uid 1001 --gid app --no-create-home app \
    && mkdir /data && chown 1001:1001 /data
WORKDIR /app
COPY --link --from=build /opt/venv /opt/venv
COPY --link --chown=1001:1001 demo ./demo
USER 1001:1001
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request as u; u.urlopen('http://localhost:8000/healthz', timeout=2)" || exit 1
ENTRYPOINT ["python", "-m", "scrapeplatform.cli"]
CMD ["api"]
