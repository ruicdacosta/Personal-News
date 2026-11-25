# syntax=docker/dockerfile:1
#
# One image, three stages:
#   deps    runtime dependencies from the lock file
#   dev     adds test and lint tooling; used by `docker build --target dev`
#   runtime the shipped image: non-root, no build tools, no test suite
#
# The package is used from /app/src via PYTHONPATH instead of being pip-installed,
# which keeps the runtime image free of build backends and setuptools.

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
WORKDIR /app

FROM base AS deps
COPY requirements.lock ./
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r requirements.lock

FROM deps AS dev
COPY requirements-dev.lock ./
RUN /opt/venv/bin/pip install --no-cache-dir -r requirements-dev.lock
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app/src
WORKDIR /app
CMD ["pytest", "-q"]

FROM base AS runtime
COPY --from=deps /opt/venv /opt/venv
COPY src ./src
RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /app/data /app/data/backups \
    && chown -R 10001:10001 /app/data
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    DI_CONFIG_DIR=/app/config
USER 10001:10001
ENTRYPOINT ["python", "-m", "daily_intelligence"]
CMD ["run"]
