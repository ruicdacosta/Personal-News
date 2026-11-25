# Development

The host is expected to have **Docker only**. Python 3.12, `pip`, `ruff`, `mypy`
and `pytest` all run inside the development image, which matches the runtime
image's interpreter and pinned dependencies.

## Build the development image

```bash
docker build --target dev -t daily-intelligence-dev .
```

The image installs `requirements.lock` and `requirements-dev.lock` once. Source
code is mounted at run time, so edits do not require a rebuild unless a
dependency changes.

## Everyday commands

```bash
# Lint
docker run --rm -v "$PWD:/app" daily-intelligence-dev ruff check src tests

# Format check (use `ruff format src tests` to apply)
docker run --rm -v "$PWD:/app" daily-intelligence-dev ruff format --check src tests

# Types
docker run --rm -v "$PWD:/app" daily-intelligence-dev mypy src

# Tests
docker run --rm -v "$PWD:/app" daily-intelligence-dev pytest -q

# Tests with coverage
docker run --rm -v "$PWD:/app" daily-intelligence-dev \
  pytest --cov=src/daily_intelligence --cov-report=term-missing

# One test file
docker run --rm -v "$PWD:/app" daily-intelligence-dev pytest tests/unit/test_timeutil.py -q
```

These are exactly the commands CI runs, minus the Docker build job.

## Running the CLI locally

Use a throwaway data directory so the repository stays clean:

```bash
mkdir -p .tmpdata
docker run --rm -v "$PWD:/app" -v "$PWD/.tmpdata:/data" \
  -e DI_DATABASE_PATH=/data/news.sqlite3 \
  daily-intelligence-dev python -m daily_intelligence validate-config

docker run --rm -v "$PWD:/app" -v "$PWD/.tmpdata:/data" \
  -e DI_DATABASE_PATH=/data/news.sqlite3 \
  daily-intelligence-dev python -m daily_intelligence stats
```

`.tmpdata/` is git-ignored. Never point a development command at the production
database or at a real webhook.

## Running the production image

```bash
docker build --target runtime -t daily-intelligence:0.1.0 .
docker run --rm --read-only --tmpfs /tmp \
  -v "$PWD/config:/app/config:ro" daily-intelligence:0.1.0 validate-config
```

## Dependency updates

Dependencies are pinned in `requirements.lock` (runtime) and
`requirements-dev.lock` (test and lint tooling). To refresh them, install the
new versions in a `python:3.12-slim` container, run `pip freeze`, and split
runtime from development packages. Record the change and its reason in
`docs/IMPLEMENTATION_STATUS.md`, then re-run the full suite and the Docker build.

## Test conventions

- No network. HTTP is exercised with `httpx.MockTransport`; Discord is never
  called for real.
- No real clock. Use `FrozenClock` from `daily_intelligence.utils.clock`.
- Temporary SQLite databases only, always under pytest's `tmp_path`.
- Fixtures for RSS/Atom live in `tests/fixtures/` and are synthetic.
- A test that only proves a module imports is not considered coverage of that
  module.

## Repository conventions

See `AGENTS.md`. In short: Conventional Commits, one coherent milestone per
commit, update `CHANGELOG.md` and `docs/IMPLEMENTATION_STATUS.md` alongside the
change, never commit secrets or runtime data.
