# Implementation status

Living record of what exists, what was verified, and what is still open.
Updated at every milestone. `docs/IMPLEMENTATION_SPEC.md` is the contract.

- Version: 0.1.0 (development)
- Branch: `feat/daily-intelligence-mvp`
- Last updated: 2026-11-25

## Milestones

| Phase | Scope | Status |
| --- | --- | --- |
| 0 | repository baseline, ignore rules, spec, AGENTS, status | in progress |
| 1 | package, CLI, validated config, SQLite migrations, logging, Docker, CI skeleton | not started |
| 2 | HTTP fetcher, RSS/Atom parsing, persistence, feed validation, verified inventory | not started |
| 3 | classification, dedup, clustering, ranking, selection, explanations | not started |
| 4 | immutable editions, preview, Discord formatting, outbox, recovery | not started |
| 5 | scheduler, reconciliation, DST, retention, backup | not started |
| 6 | security review, acceptance matrix, Docker smoke, docs | not started |
| 7 | final review and handoff | not started |

Status vocabulary: `done`, `in progress`, `blocked`, `not started`. A phase is
`done` only when its gate in the spec has actually been executed and the evidence
is recorded below.

## Environment facts

| Item | Value |
| --- | --- |
| Host Python | 3.14.4 only (no 3.12, no pip, no uv) |
| Docker | 29.7.2, Compose v5.5.0, daemon reachable |
| Build/test runtime | `python:3.12-slim` via Docker (amd64 + arm64 published) |
| Git | 2.53.0 |
| Target repo | `ruicdacosta/Personal-News`, public, default branch `main` |
| Remote write access | deploy key `~/.ssh/personal_news_deploy`, pending owner addition |

## Decision log

| # | Decision | Rationale | Reversible? |
| --- | --- | --- | --- |
| D1 | `httpx` as the single HTTP client | one client for collection and Discord, `MockTransport` makes tests trivial | yes |
| D2 | Pure-Python TF-IDF cosine instead of scikit-learn | avoids a numpy/scipy build dependency in a slim image, fully deterministic, ~100 lines | yes |
| D3 | `argparse` instead of Typer/Click | stdlib, zero dependency, sufficient for a flat command set | yes |
| D4 | stdlib `logging` with a JSON formatter | no structlog dependency; redaction is a filter we control | yes |
| D5 | APScheduler 3.x `BackgroundScheduler` with cron triggers in `Europe/Lisbon` | mature, no async runtime needed, cron handles DST via `zoneinfo` | yes |
| D6 | Development and tests run only in Docker | host has no Python 3.12 and no pip; keeps host untouched and matches production | n/a |
| D7 | No license file | owner decision pending; must not be chosen by the implementer | yes |
| D8 | Feed inventory verified live during phase 2, results recorded with dates | candidate endpoints are not evidence; ESA candidate already returned 404 | n/a |

## Verification evidence

Nothing has been executed yet beyond repository inspection. Every future entry
must name the exact command and its real result.

| Date | Check | Command | Result |
| --- | --- | --- | --- |
| 2026-11-25 | repo state | `git status --short --branch`, `git remote -v` | empty repo, one `Initial commit`, branch created |
| 2026-11-25 | docker available | `docker info` | 29.7.2, reachable |
| 2026-11-25 | python 3.12 image | `docker manifest inspect python:3.12-slim` | amd64, arm64 available |
| 2026-11-25 | live feed probe (6 URLs) | `curl -A ... -o /dev/null -w '%{http_code}'` | 5×200 with valid RSS roots, ESA candidate 404 |

## Open questions for the owner

1. License: none chosen. Add `LICENSE` when decided.
2. Production Discord webhook URL and channel: not supplied, not requested in
   chat. Owner must place it in `.env` or a secret file on the server.
3. Deployment to the home server: explicitly out of scope for this session.

## Blockers

- Push to GitHub is blocked until the owner adds
  `~/.ssh/personal_news_deploy.pub` as a write-enabled deploy key. Local commits
  continue regardless.
