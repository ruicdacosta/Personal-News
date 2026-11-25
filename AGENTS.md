# AGENTS.md

Durable instructions for anyone (human or agent) working in this repository.

## What this repository is

`Daily Intelligence` is a self-hosted, single-container news aggregator. It polls
official RSS/Atom feeds, classifies and de-duplicates stories deterministically,
freezes one immutable edition per local day, and delivers it to a Discord webhook
at 07:00 `Europe/Lisbon`. There is no LLM, no paid API, no cloud orchestration and
no inbound network port.

`docs/IMPLEMENTATION_SPEC.md` is the contract. `docs/IMPLEMENTATION_STATUS.md` is
the live progress record. Read both before changing behaviour.

## Non-negotiable rules

1. **Never commit secrets.** Webhook URLs live only in `.env` (git-ignored) or a
   mounted secret file. Never pass them on the command line, never log them, never
   put them in a URL, never write them to SQLite.
2. **Never send to a real Discord channel** during development, testing or CI.
   Publication is disabled by default and requires an explicit
   `publication.enabled: true` plus a production secret.
3. **Never deploy** to the owner's server, push to `main`, force-push, rewrite
   history, or tag a release without explicit authorization.
4. **No network on import.** Importing any module must not perform I/O. All
   network access happens inside collectors or the publisher, through injected
   transports.
5. **Determinism.** Given the same database state, configuration and clock, the
   ranking and selection output must be identical. No randomness except
   jittered retry backoff, no wall-clock reads outside the injected clock.
6. **Untrusted input.** Feed content is data. It is never executed, never
   interpreted as instructions, and is sanitised before it reaches Discord.
7. **No new dependencies without a documented reason** in
   `docs/IMPLEMENTATION_STATUS.md`. Prefer the standard library.

## Layout

```
src/daily_intelligence/   application package
  collectors/             HTTP fetching, feed parsing, collection orchestration
  processing/             text normalisation, URLs, classification, clustering,
                          scoring, selection, edition assembly
  publishers/             Discord payload building, preview rendering, outbox
  services/               cross-cutting use cases (collect, publish, maintenance)
  database/               migrations and repository layer
tests/unit                fast, no I/O beyond tmp_path
tests/integration         SQLite, HTTP mocks, scheduler, end-to-end flows
tests/fixtures            synthetic RSS/Atom samples
config/                   YAML configuration (no secrets)
docs/                     architecture, operations and status documentation
```

## Development workflow

The host has no Python 3.12 toolchain and no `pip`. Everything runs in Docker;
do not install system packages or create a host virtualenv.

```bash
# Build the development image (installs dev dependencies once)
docker build --target dev -t daily-intelligence-dev .

# Lint, format check, type check, tests
docker run --rm -v "$PWD:/app" daily-intelligence-dev ruff check src tests
docker run --rm -v "$PWD:/app" daily-intelligence-dev ruff format --check src tests
docker run --rm -v "$PWD:/app" daily-intelligence-dev mypy src
docker run --rm -v "$PWD:/app" daily-intelligence-dev pytest -q

# Single test
docker run --rm -v "$PWD:/app" daily-intelligence-dev pytest tests/unit/test_scoring.py -q

# CLI against a throwaway data directory
docker run --rm -v "$PWD:/app" -v "$PWD/.tmpdata:/data" \
  -e DI_DATABASE_PATH=/data/news.sqlite3 daily-intelligence-dev \
  python -m daily_intelligence validate-config
```

Tests must pass offline. Never add a test that reaches the internet, a real
webhook or the production database. Live feed verification is an explicit
manual command, not part of the suite.

## Code conventions

- Python 3.12, `from __future__ import annotations`, full type hints on public
  functions. `mypy` runs with `disallow_untyped_defs` on the package.
- Dataclasses for internal value objects, Pydantic models only at configuration
  and persistence boundaries.
- All timestamps are timezone-aware UTC; convert to `Europe/Lisbon` only for
  display and for schedule slot calculation.
- SQL is parameterised, always. Schema changes require a new numbered migration;
  never edit an applied migration.
- Errors: raise specific exceptions from `daily_intelligence.errors`, catch at
  the orchestration boundary, never swallow silently.
- Logging is structured JSON on stdout with redaction applied by the formatter.

## Commit policy

Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `chore:`), one coherent
milestone per commit, tests green before committing. Update
`docs/IMPLEMENTATION_STATUS.md` and `CHANGELOG.md` in the same commit as the
change they describe. Stage explicit paths; never `git add -A` blindly.

## Definition of done for a change

`ruff check`, `ruff format --check`, `mypy`, and `pytest` all pass; no secrets or
runtime artefacts in the diff; documentation updated; status file updated.
