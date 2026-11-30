# Test and verification report

Recorded at the end of phase 6 on 2026-11-27, updated at the end of phase 8 on
2026-11-28. Everything here was executed in Docker against the working tree; no
test used the internet, a real Discord webhook or the production database.

## Environment

| Item | Value |
| --- | --- |
| Host | Linux, no Python 3.12 toolchain |
| Build/test image | `python:3.12-slim`, target `dev` |
| Python | 3.12.16 |
| Docker | 29.7.2 |
| Compose | v5.5.0 |
| Test clock | frozen at `2026-11-25T07:00:00Z` where relevant |
| Test webhook | fake `discord.com` URL via `httpx.MockTransport` |

## Gate results

| Check | Command | Result |
| --- | --- | --- |
| Lint | `ruff check src tests` | all checks passed, 71 files |
| Format | `ruff format --check src tests` | 71 files already formatted |
| Types | `mypy src` | success, 38 source files |
| Tests | `pytest` | 325 passed in 16 s |
| Coverage | `pytest --cov --cov-report=term` | 87% total, 325 passed |
| Compose | `docker compose config --quiet` | exit 0 |
| Runtime image | `docker build --target runtime -t daily-intelligence:0.1.0 .` | built |
| Image identity | `docker image inspect ...` | `User=10001:10001`, `ExposedPorts=null` |
| Non-root | `docker run --entrypoint id ... -u` | `10001` |

## Coverage by area

| Area | Coverage |
| --- | --- |
| processing (classification, similarity, scoring, selection, text, URLs) | 88–99% |
| collectors (HTTP, feed, orchestration) | 87–92% |
| database (connection, migrations, repository) | 87–93% |
| editions, publishing, maintenance | 89–94% |
| scheduler | 75% |
| CLI | 64% |
| **Total** | **87%** |

The CLI is exercised end-to-end for the paths that matter (preview, publish
refusal, backup, cleanup, restore, healthcheck) but its formatting branches are
not all covered. Core ranking, persistence and delivery logic is above the 80%
target.

## Phase 8 update (2026-11-28)

The single-message digest and the YouTube sources landed on top of phase 7. The
full gate re-ran green in the dev image: `ruff check`, `ruff format --check`,
`mypy src` and `pytest` (326 tests, no live network, no real webhook). The live
`validate-feeds --live` pass reported all 43 enabled sources healthy and the
local preview of the 2026-11-28 edition rendered exactly one message within all
Discord limits. Refinements after that pass added per-story "square" embeds with
YouTube thumbnails, thirty-word descriptions, a short header with a trailing
source-health note, and a `source_only` Video Picks category that keeps only the
latest video of each channel; the inverted diversity fallback that re-added
same-source videos was fixed.

## Phase 9 update (2026-11-28)

A second round of refinements kept the full gate green: `ruff check`,
`ruff format --check`, `mypy src` and `pytest` (335 tests, no live network, no real
webhook). `validate-feeds --live` reported all 44 enabled sources healthy after
the PT curation, robotics expansion and `nature` replacement. New offline coverage
includes webhook message deletion (endpoint, 404, 429, invalid id), a backdated
edition age-label regression, cleanup dry-run/success/failure in the delivery
state machine, the guaranteed per-category fallback embeds, and exclusion of
disabled sources from new edition candidates. The final throwaway-DB preview of
2026-11-25 rendered one message, 19-char header, one embed per non-empty category,
meaningful age labels and no articles from removed feeds.

## Phase 10 update (2026-11-28)

The Discord digest was rewritten as an inline field grid: one story per tile, with
a separate thumbnail strip for the two YouTube stories (never duplicated as tiles).
A full gate re-ran green in the dev image:
`ruff check`, `ruff format --check`, `mypy src` and `pytest -q`. New offline coverage
asserts inline-field tiles and column count, 25-fields-per-embed chunking, field name
and value caps, the video thumbnail strip with no duplicate stories, clickable and
escaped headlines, absolute timestamps, and that the per-category fallback still
gives every non-empty category its own embed. The backdated-age integration test now
checks field values as well as embed descriptions. A throwaway-DB preview of
2026-11-28 rendered one message with grid tiles, both video thumbnails and the
source-health note within all Discord limits; no webhook was used.

## Phase 11 update (2026-11-28)

The grid was refined to two story tiles per desktop row. Invisible zero-width-space
inline fields fill Discord's third row slot after every pair of tiles, and a short
category is padded so the next theme always starts at the beginning of a new row.
Grid embeds are chunked on whole rows (24 fields, under the 25-field Discord cap).
The video thumbnail strip is unchanged. A full gate re-ran green in the dev image:
`ruff check`, `ruff format --check`, `mypy src` and `pytest -q`. New offline coverage
checks two-tile rows, blank spacer positions, category row breaks, whole-row chunking
and that blank fields never appear as stories. A throwaway-DB preview of 2026-11-28
rendered one message with the two-column layout and both video thumbnails within all
Discord limits; no webhook was used for the change.

## Phase 12 update (2026-11-28)

Per-category caps were made even (International 2, Portugal 4, Politics 2, AI 2,
Robotics 4, Energy 2, Scientific 2, Space 2, Video Picks 2) and the global
`min_score` dropped from 55 to 40 so the caps are reachable. A throwaway-DB
selection diagnostic produced 22 stories with every category count even. New
configuration coverage asserts the shipped caps and threshold, so an accidental
odd cap cannot reintroduce half-empty rows. A full gate re-ran green in the dev
image: `ruff check`, `ruff format --check`, `mypy src` and `pytest -q` (341 tests).
A throwaway-DB preview of 2026-11-28 produced one message with 20 grid tiles and
the unchanged two-video strip; every category occupies whole two-tile rows, and
the payload stays within Discord's field, embed and text limits. No webhook was
used for the change.

## Phase 13 update (2026-11-28)

The preferred layout is now one coloured embed per non-empty category, each with
two-column inline tiles and blank third-slot spacers, followed by the unchanged
two-video thumbnail strip. The shared grid and description-line embeds remain
fallbacks for editions that exceed Discord's embed or text budget. New offline
coverage checks per-category embed titles and colours, category ordering, and
whole-row chunking of the shared-grid fallback; existing checks were updated for
the new preferred layout. A full gate re-ran green in the dev image: `ruff check`,
`ruff format --check`, `mypy src` and `pytest -q` (342 tests). A throwaway-DB
preview of 2026-11-28 produced one message with 10 embeds — 8 titled category
embeds plus 2 video cards — 20 tiles on whole rows, 5,950/6,000 embed text, and
all Discord limits respected. No webhook was used for the change.

## Phase 14 update (2026-11-30)

The inventory was curated to 22 verified mainstream/specialist sources, Space was
replaced by Football (A Bola, Record, Maisfutebol), story descriptions grew from
30 to 50 words, and Discord message retention changed from seven days to one day
with the scheduled cleanup moved to `scheduler.discord_cleanup_time` (07:05, just
after publication). The full gate re-ran green in the dev image: `validate-config`
(version `1235cb0f19a7`, 22 sources, 9 categories), `ruff check src tests`,
`ruff format --check src tests`, `mypy src` and `pytest -q` (344 tests, no live
network, no real webhook). A manual `validate-feeds --live` pass reported all 22
enabled sources healthy with zero failures. A fresh throwaway database collected
648 articles from 22 sources, and `preview --date 2026-11-30 --json` rendered one
message with a 19-character header, 10 embeds (8 titled category embeds plus 2
video cards), 18 story tiles, 2 unchanged YouTube thumbnails and 5,747/6,000
embed text, with every description within the 50-word cap and all Discord limits
respected. No production webhook was used and no existing message was deleted.

## Test groups

| Group | What it proves |
| --- | --- |
| `tests/unit/test_configuration.py` | precedence, typed env overrides, ranking overrides, validation, shipped even caps and score floor, secrets, redaction |
| `tests/unit/test_feed_parser.py` | RSS 2.0, Atom, RDF, Unicode, dates, empty/malformed/DTD rejection |
| `tests/unit/test_http_client.py` | retries, 429/5xx classes, `Retry-After`, deadline, SSRF pinning |
| `tests/unit/test_classification.py` | priors, bilingual phrases, title/description weights, caps, negatives |
| `tests/unit/test_clustering.py` | URL, exact title, fuzzy and TF-IDF escalation, window, determinism |
| `tests/unit/test_scoring.py` | formula, half-life, component bounds, rejection reasons |
| `tests/unit/test_selection.py` | caps, history, diversity fallback, tie-breaks |
| `tests/unit/test_discord_payloads.py` | escaping, links, 2,000/10/25/6,000 limits, one-message per-category embeds with two-column tiles and blank spacers, shared-grid and description-line fallbacks, video thumbnail strip, compact descriptions, truncation, hashes |
| `tests/unit/test_discord_client.py` | confirmed, 429, 5xx, 4xx, connect error, read timeout, redaction |
| `tests/unit/test_schedule.py` | normal day, spring shift, autumn fold, instant dedupe, next slot |
| `tests/integration/test_collection.py` | persistence, source health, run record, failure isolation |
| `tests/integration/test_processing.py` | deterministic classification/scores/clusters, history suppression |
| `tests/integration/test_editions.py` | freeze, idempotency, snapshots, history, preview isolation |
| `tests/integration/test_publishing.py` | confirmed, partial, ambiguous, retry, crash recovery, reconciliation, tamper |
| `tests/integration/test_scheduler.py` | catch-up, heartbeat, armed/unarmed startup, missed deadline, locks, job sets |
| `tests/integration/test_maintenance.py` | retention, snapshot preservation, backup rotation, restore refusal/round trip |
| `tests/integration/test_*_cli.py` | exit codes, JSON output, refusal paths, maintenance commands |

## Docker smoke

The runtime image was built and run with the production hardening flags:

```bash
docker run --rm --read-only --tmpfs /tmp:size=16m,mode=1777 \
  --cap-drop ALL --security-opt no-new-privileges:true \
  -v "$PWD/config:/app/config:ro" -v /tmp/di-runtime:/app/data \
  daily-intelligence:0.1.0 validate-config --json
```

Result: exit 0, 43 enabled sources, 9 enabled categories, publication disabled,
no webhook present.

A seeded data volume was then used to start the scheduler:

- `run` registered the nine collection slots plus `prepare`, `publish`,
  `deadline`, `heartbeat` and `maintenance`;
- startup skipped catch-up because the latest run was fresh;
- `SIGTERM` produced a clean scheduler shutdown and `scheduler.stopped_at`;
- `healthcheck --json` returned `status: ok`, schema 1, heartbeat 10 s,
  zero ambiguous messages;
- no collection run was added during the smoke, confirming no live fetch.

The maintenance smoke on a throwaway database produced:

- `backup --json`: verified snapshot, schema 1;
- `cleanup --dry-run --json`: zero prunes on a fresh database;
- `restore` without `--confirm`: refusal with exit code 3.

## Not verified here

| Item | Reason |
| --- | --- |
| Real Discord delivery | prohibited by the development rules; mock transport only |
| Live feed fetch | prohibited in the test suite; inventory was verified manually on 2026-11-25 |
| Deployment to the owner's server | explicitly out of scope |
| Push to GitHub | verified manually to the `personalnews` remote on `feat/daily-intelligence-mvp` (not a test-suite action) |
| License | owner decision pending |
| Long-running 24/7 soak | not performed in this session |

## Reproduce

```bash
docker build --target dev -t daily-intelligence-dev .
docker run --rm -v "$PWD:/app" daily-intelligence-dev ruff check src tests
docker run --rm -v "$PWD:/app" daily-intelligence-dev ruff format --check src tests
docker run --rm -v "$PWD:/app" daily-intelligence-dev mypy src
docker run --rm -v "$PWD:/app" daily-intelligence-dev pytest
docker run --rm -v "$PWD:/app" daily-intelligence-dev pytest --cov --cov-report=term
```
