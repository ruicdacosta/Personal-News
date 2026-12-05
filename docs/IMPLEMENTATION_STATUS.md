# Implementation status

Living record of what exists, what was verified, and what is still open.
Updated at every milestone. `docs/IMPLEMENTATION_SPEC.md` is the contract.

- Version: 0.1.0 (development)
- Branch: `feat/daily-intelligence-mvp`
- Last updated: 2026-12-04

## Milestones

| Phase | Scope | Status |
| --- | --- | --- |
| 0 | repository baseline, ignore rules, spec, AGENTS, status | done |
| 1 | package, CLI, validated config, SQLite migrations, logging, Docker, CI skeleton | done |
| 2 | HTTP fetcher, RSS/Atom parsing, persistence, feed validation, verified inventory | done |
| 3 | classification, dedup, clustering, ranking, selection, explanations | done |
| 4 | immutable editions, preview, Discord formatting, outbox, recovery | done |
| 5 | scheduler, reconciliation, DST, retention, backup | done |
| 6 | security review, acceptance matrix, Docker smoke, docs | done |
| 7 | final review and handoff | done |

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
| Remote write access | deploy key `~/.ssh/personal_news_deploy`, configured; pushes go to the `personalnews` remote on `feat/daily-intelligence-mvp` |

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
| D8 | Feed inventory verified live during phase 2, results recorded with dates | candidate endpoints are not evidence; ESA candidates already returned 404 | n/a |
| D9 | Runtime image imports the package from `/app/src` via `PYTHONPATH` | avoids installing setuptools/build backends into the shipped image; `python -m daily_intelligence` is the supported entry point | yes |
| D10 | Category↔source association lives only on the source | one source of truth, no duplicated lists to drift; `Configuration.sources_for_category()` derives the reverse map | yes |
| D11 | Category config cannot exceed the global per-category cap | avoids silently clamping an operator's explicit number | yes |
| D12 | Two lock files: `requirements.lock`, `requirements-dev.lock` | keeps pytest/ruff/mypy out of the runtime image while CI installs exactly what was tested | yes |
| D13 | RSS 1.0 `dc:date` is treated as an updated timestamp, and normalisation falls back to it when no publication date exists | matches how `feedparser` exposes RDF and keeps `dw_world`/`science_org_news` articles dateable without guessing | yes |
| D14 | `is_update` reflects content changes only; a GUID-only change is provenance metadata | avoids flagging an unchanged story as a revision in the edition | yes |
| D15 | Classification relevance is `0.55*prior + 0.45*keyword_score`, with `keyword_score = min(1, weighted_hits/2.5)` | gives feed associations a strong baseline while requiring real phrase evidence for cross-category placement; constants are documented and tested | yes |
| D16 | Novelty compares `first_seen_at` with the latest collection run start | grounded in stored state rather than a magic "recent" window; deterministic and explainable | yes |
| D17 | A cluster contributes only categories accepted for its chosen representative | guarantees one article per story without a second assignment pass; keeps explanations consistent with the displayed article | yes |
| D18 | Derived clusters are replaced on every processing run | clusters describe the current candidate window; retaining stale ones would confuse `explain-score` and future edition assembly | yes |
| D19 | An edition id is `date-sha256(alias\|date)[:8]`, unique per destination alias and local date | makes the same edition reproducible across restarts while allowing a future second destination without collisions | yes |
| D20 | The outbox stores canonical payload JSON plus a SHA-256 hash, and publishing verifies the stored payload against that hash | detects database tampering and preserves the frozen payload even if configuration changes after preparation | yes |
| D21 | Delivery outcomes are classified conservatively: connect failures and `429` are retryable; uncertain `5xx`, read timeouts and crashes during send are ambiguous | never auto-resends a message that may already be visible in Discord; the operator resolves ambiguity explicitly | yes |
| D22 | Retry backoff is exponential with jitter derived from the message id and attempt number | avoids thundering herds without introducing non-determinism in tests or run-to-run payload hashes | yes |
| D23 | `preview` may refresh derived processing state but never writes editions, history or outbox rows | gives an accurate local rendering without changing what a later scheduled publication would send | yes |
| D24 | Wall-clock slots are resolved through `zoneinfo` and deduplicated by instant | keeps 07:00 meaningful in Lisbon while making the spring/autumn transitions deterministic and free of duplicate jobs | yes |
| D25 | APScheduler uses an in-memory job store; schedules are rebuilt from configuration each start and operational state lives in SQLite | avoids adding SQLAlchemy just for persistence; SQLite remains the single source of operational truth | yes |
| D26 | Every workflow takes a short-lived per-operation file lock instead of a lifetime scheduler lock | manual `collect`, `preview`, `publish` and `backup` can run between jobs; overlap is refused rather than corrupting state | yes |
| D27 | Scheduled preparation and publication are armed only when publication is enabled **and** a production webhook resolves | an unarmed install can never freeze an edition or write delivery history by accident | yes |
| D28 | Startup catch-up runs at most once per `startup_catchup_max_age_minutes`; the deadline sweep marks only `prepared` editions past the local recovery deadline as `missed` | makes restarts cheap and prevents a late scheduler from sending yesterday's digest | yes |
| D29 | Backup and restore use SQLite's online backup API, not file copies | consistent WAL-safe snapshots; restore works across filesystems and refuses the live database path | yes |
| D30 | Retention prunes raw articles, history, old runs and empty clusters, but keeps edition snapshots and delivery history unless explicitly configured otherwise | preserves what was actually sent while bounding the raw corpus | yes |
| D31 | `DI__RANKING__...` overrides merge into `ranking.yaml`, while other list files stay file-only | restores the documented `defaults < YAML < environment` precedence for the one nested policy file that benefits from it without inventing an env syntax for lists | yes |
| D32 | One edition is delivered as exactly one Discord message: a short header in content, one embed "square" per story when it fits, otherwise one embed per non-empty category with overflow into content (layout later superseded by D45) | the owner asked for a single notification and UI-like squares; fallback shortens story metadata before any split could happen | yes |
| D33 | Story descriptions are truncated to fifty words before publishing; metadata (age, alternates) and full excerpts are dropped first | the owner wanted longer story context; fifty words gives usable context while keeping one message within Discord's budget | yes |
| D34 | YouTube channels live in a dedicated `video_picks` category, last in display order | “Le Dessous des Cartes” is geopolitical and “Razão Automóvel” is automotive, so neither maps cleanly onto an existing category | yes |
| D35 | `video_picks` is `source_only` and keeps the latest eligible video per source; the diversity fallback never re-adds a source already at its per-source cap | the owner asked for just the last video of each channel; the inverted fallback was adding duplicate videos from the same channel | yes |
| D36 | The digest header is only `# News — <date>`; source health moves to a small trailing note (`DI · N healthy · M failed`) | keeps the notification headline clean while retaining the at-a-glance health signal | yes |
| D37 | Fallback layout gives every non-empty category its own embed; if the first chunk cannot fit, try a shorter style instead of demoting a category to plain text | the owner asked for a clean single notification with each category visibly sectioned, not a wall of bold text | yes |
| D38 | Age labels use the newest selected publication time as their reference when an edition was prepared before some of its articles were published | backdated/catch-up editions otherwise showed a misleading `1 min` after negative ages were clamped | yes |
| D39 | Portuguese News is PT-only: `cnn_portugal` added; `the_portugal_news` and `portugal_resident` removed | the owner asked for RTP, Observador, Público, ECO, Dinheiro Vivo and CNN Portugal; the two English feeds dilute the Portuguese section | yes |
| D40 | International vs Politics follows a policy split: government, elections, diplomacy, EU decisions, rates, inflation and trade go to Politics; International keeps conflict, humanitarian, society and culture | the two categories overlapped heavily; world feeds are associated with both so policy stories can score in Politics | yes |
| D41 | Robotics gains two feeds and a wider EN/PT autonomy vocabulary | the owner asked for more feeds and broader keywords; no story cap or priority change was requested | yes |
| D42 | Webhook deletion is opt-in: a daily `discord-cleanup` job deletes this webhook's confirmed messages older than one day (404 = already gone), and a manual `cleanup-messages` requires `--dry-run` or `--confirm` | the owner chose one-day retention with a 07:05 cleanup just after publication, so only the current edition remains in the channel; webhooks can delete only their own messages, so other content is never touched | yes |
| D43 | `candidate_articles()` excludes disabled sources | a removed feed must stop contributing to new editions; history and immutable edition snapshots keep their rows | yes |
| D44 | `nature` replaced by `science_org_news` | Nature serves an HTML challenge/CSP document to the container, which the safe XML parser rejects | yes |
| D45 | Preferred digest layout is an inline field grid with a separate video thumbnail strip (column count later superseded by D46) | the owner asked for one story per tile; inline fields cannot carry images, so the two YouTube stories keep their thumbnails in a short strip and are not duplicated as tiles; per-category embeds remain the final fallback | yes |
| D46 | Two story tiles per desktop row; invisible blank inline fields fill Discord's third slot and pad a short category so every new theme starts on a fresh row | the owner preferred two tiles per row and asked that a new category not share a line with the previous one; blank fields use the available inline slots instead of adding messages or embeds | yes |
| D47 | Even shipped per-category caps (International 2, Portugal 4, Politics 2, AI 2, Robotics 4, Energy 2, Scientific 2, Football 2, Video Picks 2) and a global `min_score` of 40 | the owner asked for even story counts so no category leaves a half-empty row; at 55 several categories had only one eligible story, so the floor was lowered while keeping caps as ceilings and deterministic score-first selection | yes |
| D48 | Preferred layout is one coloured embed per non-empty category, each with two-column inline tiles; the shared grid and description-line embeds are fallbacks | the owner asked why the digest split into two grid embeds and preferred category-separated embeds; the two YouTube thumbnails stay in their own strip; 8 category embeds plus 2 video cards reach Discord's 10-embed limit exactly, so oversized editions shorten styles then fall back to the shared grid | yes |
| D49 | Deploy from `/srv/homeserver/daily-intelligence` as a registered `hs` stack with `restart: unless-stopped`, `TZ=Europe/Lisbon`, required `env_file`, bind-mounted `./data:/app/data`, no published ports and central SQLite backup | the owner explicitly asked to enable and start the scheduler with the same architecture as the other homeserver services; the webhook stays only in the 600 `.env`, and an already published edition is not resent on startup | yes |
| D50 | The feed inventory was curated down to 22 mainstream/verified sources: established outlets for International, Portugal, Politics and Football, a small high-signal specialist set for AI, Robotics, Energy and Scientific | the owner asked for curated mainstream sources instead of long-tail niche feeds; live validation on 2026-11-30 reported all 22 enabled sources healthy | yes |
| D51 | Football replaces Space as category 7 (`max_articles: 2`, `max_per_source: 1`, `FOOT` tag) using A Bola, Record and Maisfutebol; `o JOGO` and Jornal de Notícias were excluded | the owner chose football over space and asked for those three football outlets; neither `o JOGO` nor JN exposes a usable RSS endpoint after probing their candidate paths and sitemaps, and guessed scrapers were refused | yes |
| D52 | The digest cleanup time is configurable as `scheduler.discord_cleanup_time` (07:05) with validation that it follows publication and precedes the recovery deadline | the owner chose a daily cleanup just after the 07:00 send; the previous hardcoded 03:45 could leave yesterday's message visible all morning | yes |
| D53 | YouTube thumbnails are preserved in a separate video strip rather than as story tiles; the strip and the 8 category embeds reach Discord's 10-embed limit exactly | inline fields cannot carry images; an oversized edition shortens story styles first, then falls back to the shared grid rather than splitting into multiple messages | yes |
| D54 | Stories and video cards carry `NEW`/`UPDATE` badges. Feed image metadata comes from media fields, enclosures or the summary `<img>`, never from fetching article pages. `articles.revised_at` is sticky, and the badge is frozen in `edition_articles`. | history plus the revision timestamp makes new and revised stories visible; snapshotting the badge keeps `expected_messages()` and reconciliation hashes stable after live state changes | yes |
| D55 | Category thumbnails are not rendered after visual review; only video cards keep thumbnails. | Discord anchors an embed thumbnail beside the body, squeezing the two-column inline grid; removing the thumbnail restores full-width tiles, and grid readability matters more than a decorative per-category image | yes |

## Verification evidence

| Date | Check | Command | Result |
| --- | --- | --- | --- |
| 2026-11-25 | repo state | `git status --short --branch`, `git remote -v` | empty repo, one `Initial commit`, branch created |
| 2026-11-25 | docker available | `docker info` | 29.7.2, reachable |
| 2026-11-25 | python 3.12 image | `docker manifest inspect python:3.12-slim` | amd64, arm64 available |
| 2026-11-25 | live feed probe (43 URLs) | `curl -A ... -w '%{http_code}'` plus root-element and item count | 41 usable, 11 publisher-level rejections (see `docs/RSS_SOURCES.md`) |
| 2026-11-25 | lint | `ruff check src tests` | all checks passed |
| 2026-11-25 | format | `ruff format --check src tests` | 22 files already formatted |
| 2026-11-25 | types | `mypy src` | success, 13 source files |
| 2026-11-25 | tests | `pytest -q` | 60 passed |
| 2026-11-25 | phase 2 lint | `ruff check src tests` | all checks passed, 42 files |
| 2026-11-25 | phase 2 format | `ruff format --check src tests` | 42 files already formatted |
| 2026-11-25 | phase 2 types | `mypy src` | success, 25 source files |
| 2026-11-25 | phase 2 tests | `pytest` | 183 passed in 6.61 s |
| 2026-11-25 | feed fixtures | `pytest tests/unit/test_feed_parser.py` | RSS 2.0, Atom, RDF, Unicode, dates, empty, malformed, DTD all covered |
| 2026-11-25 | CLI offline feed check | `python -m daily_intelligence validate-feeds` | 41 enabled, all verified, exit 0 |
| 2026-11-25 | CLI listing | `list-articles` on migrated DB, then on missing DB | empty list exit 0; missing DB exit 1 with actionable message |
| 2026-11-26 | phase 3 lint | `ruff check src tests` | all checks passed |
| 2026-11-26 | phase 3 format | `ruff format --check src tests` | 55 files already formatted |
| 2026-11-26 | phase 3 types | `mypy src` | success, 32 source files |
| 2026-11-26 | phase 3 tests | `pytest` | 234 passed in 6.78 s |
| 2026-11-26 | classification | `pytest tests/unit/test_classification.py` | priors, bilingual phrases, caps, negatives and exclusions covered |
| 2026-11-26 | clustering | `pytest tests/unit/test_clustering.py` | exact title, URL, fuzzy, TF-IDF, window and determinism covered |
| 2026-11-26 | scoring/selection | `pytest tests/unit/test_scoring.py tests/unit/test_selection.py` | formula, half-life, caps, diversity fallback, history and ties covered |
| 2026-11-26 | processing pipeline | `pytest tests/integration/test_processing.py` | persistence, determinism, history suppression and `explain-score` CLI covered |
| 2026-11-26 | phase 4 lint | `ruff check src tests` | all checks passed |
| 2026-11-26 | phase 4 format | `ruff format --check src tests` | 64 files already formatted |
| 2026-11-26 | phase 4 types | `mypy src` | success, 35 source files |
| 2026-11-26 | phase 4 tests | `pytest` | 286 passed in 11.82 s |
| 2026-11-26 | Discord payloads | `pytest tests/unit/test_discord_payloads.py` | escaping, links, header counts, 2,000/10/6,000 limits, splitting, truncation and hash stability covered |
| 2026-11-26 | Discord client | `pytest tests/unit/test_discord_client.py` | `wait=true`, 2xx, 429, 5xx, 4xx, connect error, read timeout and URL-redaction paths covered |
| 2026-11-26 | edition freeze | `pytest tests/integration/test_editions.py` | idempotency, snapshots, history, alternate links, preview isolation and empty edition covered |
| 2026-11-26 | delivery state machine | `pytest tests/integration/test_publishing.py` | confirmed, partial, ambiguous, retry, retry exhaustion, crash recovery, reconciliation and outbox tampering covered |
| 2026-11-26 | delivery CLI | `pytest tests/integration/test_delivery_cli.py` | preview side effects, show-edition, reconcile and refusal exit codes covered |
| 2026-11-26 | CLI smoke | `preview --date 2026-11-25`, `publish` without `--confirm`, `test-webhook` without `--confirm` | preview rendered an empty edition; both refusals exit 3 |
| 2026-11-27 | phase 5 lint | `ruff check src tests` | all checks passed, 71 files |
| 2026-11-27 | phase 5 format | `ruff format --check src tests` | 71 files already formatted |
| 2026-11-27 | phase 5 types | `mypy src` | success, 38 source files |
| 2026-11-27 | phase 5 tests | `pytest` | 321 passed in 16.32 s |
| 2026-11-27 | schedule/DST | `pytest tests/unit/test_schedule.py` | normal day, spring shift, autumn fold, instant deduplication and next-slot crossing covered |
| 2026-11-27 | scheduler lifecycle | `pytest tests/integration/test_scheduler.py` | catch-up coalescing, heartbeat, armed/unarmed startup, missed deadlines, confirmed-delivery idempotency, wall-clock/elapsed job sets and lock contention covered |
| 2026-11-27 | retention/backup/restore | `pytest tests/integration/test_maintenance.py tests/integration/test_maintenance_cli.py` | dry run, snapshot preservation, explicit edition retention, backup rotation, confirmation refusal, invalid-file rejection, live-path refusal and CLI round trip covered |
| 2026-11-27 | phase 5 CLI smoke | `backup`, `cleanup --dry-run`, `restore` without `--confirm`, `run` with SIGTERM | backup verified schema 1; dry run reported zero prunes on a fresh DB; restore refused with exit 3; scheduler started, registered jobs, skipped catch-up on fresh data and shut down cleanly |
| 2026-11-27 | phase 6 lint/format/types | `ruff check`, `ruff format --check`, `mypy src` | all checks passed; 71 files formatted; 38 source files typed |
| 2026-11-27 | phase 6 tests | `pytest` | 322 passed in 16.18 s |
| 2026-11-27 | coverage | `pytest --cov --cov-report=term` | 87% total; core processing 96–99%, repository 93%, delivery 90% |
| 2026-11-27 | ranking env precedence | `pytest tests/unit/test_configuration.py` | `DI__RANKING__THRESHOLDS__MIN_SCORE` and `DI__RANKING__HISTORY__SUPPRESSION_DAYS` override YAML |
| 2026-11-27 | Compose validation | `docker compose config --quiet` | exit 0 |
| 2026-11-27 | runtime image | `docker build --target runtime -t daily-intelligence:0.1.0 .` | built; `User=10001:10001`, `ExposedPorts=null` |
| 2026-11-27 | hardened unarmed start | read-only rootfs, tmpfs `/tmp`, cap drop, no-new-privileges, config read-only | `validate-config` exit 0, 41 sources, 8 categories, publication disabled |
| 2026-11-27 | runtime scheduler smoke | seeded volume, `run`, then SIGTERM | jobs registered, fresh-data catch-up skipped, clean shutdown, no collection run added |
| 2026-11-27 | runtime healthcheck | `healthcheck --json` | `status: ok`, schema 1, heartbeat 10 s, zero ambiguous messages |
| 2026-11-27 | documentation set | `docs/ARCHITECTURE.md`, `INSTALLATION.md`, `CONFIGURATION.md`, `DISCORD_SETUP.md`, `SECURITY.md`, `TROUBLESHOOTING.md`, `BACKUP_RESTORE.md`, `ACCEPTANCE.md`, `TEST_REPORT.md` | written and cross-linked from README |
| 2026-11-28 | phase 7 review | `git diff --check`, secret and unfinished-marker scan, documentation link check | no whitespace errors, no real webhook URLs, no unfinished-work markers, every README doc path exists |
| 2026-11-28 | digest refinements | `pytest -q`, `ruff check`, `ruff format --check`, `mypy src`, live `preview --date 2026-11-28` | 326 tests pass, all gates green; preview selects 19 stories with 2 latest YouTube videos, one message, all Discord limits respected |
| 2026-11-28 | handoff | `docs/HANDOFF.md` | state, owner actions, verification snapshot, limitations and repository map recorded |
| 2026-11-28 | single-message digest | `pytest tests/unit/test_discord_payloads.py`, live `preview --date 2026-11-28` | one message, content 950 chars, 6 embeds, 5,933 embed text, 25 stories |
| 2026-11-28 | source re-validation | `validate-feeds --live` | 43 enabled sources, all ok, 0 failed |
| 2026-11-28 | source curation validation | `validate-feeds --live` | 44 enabled sources, all ok, 0 failed after PT/robotics changes and `nature` replacement |
| 2026-11-28 | final gate | `ruff check`, `ruff format --check`, `mypy src`, `pytest -q` | all checks passed; 71 files formatted; 38 source files typed; 335 tests pass |
| 2026-11-28 | fallback/age/PT preview | `preview --date 2026-11-25 --json` on throwaway DB | one message, 19-char header, 8 embed sections (all non-empty categories), age labels present, zero The Portugal News stories |
| 2026-11-28 | disabled-source regression | `pytest tests/integration/test_processing.py` | articles from disabled sources excluded from new candidates |
| 2026-11-28 | grid layout | `pytest tests/unit/test_discord_payloads.py tests/integration/test_editions.py` | inline two-column tiles with blank spacers, category row breaks, whole-row 24-field chunking under the 25-field cap, video thumbnail strip with no duplicate tiles, field length caps, category fallback and age labels covered |
| 2026-11-28 | grid layout preview | `preview --date 2026-11-28 --json` on throwaway DB | one message, inline grid tiles, two video thumbnails, source-health note, all Discord limits respected |
| 2026-11-28 | two-column gate | `ruff check`, `ruff format --check`, `mypy src`, `pytest -q` | all checks passed; 71 files formatted; 38 source files typed; 340 tests collected and passing |
| 2026-11-28 | two-column preview | `preview --date 2026-11-28 --json` on throwaway DB | one message, two tiles per row with blank third slots, each category starting on a fresh row, two video thumbnails, all Discord limits respected |
| 2026-11-28 | even-cap diagnostic | `ProcessingService.run()` on a throwaway DB with 2026-11-28 history reset | 22 selected, all counts even: robotics 4, video_picks 2, space 2, portugal 4, politics 2, international 2, scientific 2, energy 2, ai 2 |
| 2026-11-28 | even-cap gate | `ruff check`, `ruff format --check`, `mypy src`, `pytest -q` | all checks passed; 71 files formatted; 38 source files typed; 341 tests collected and passing |
| 2026-11-28 | even-cap preview | `preview --date 2026-11-28 --json` on throwaway DB | one message, 22 stories (20 grid tiles + 2 videos), every category on whole two-tile rows, 30 fields in `[24, 6]` embeds, 5,779/6,000 embed text, two video thumbnails, no duplicate tiles, all Discord limits respected |
| 2026-11-28 | per-category gate | `ruff check`, `ruff format --check`, `mypy src`, `pytest -q` | all checks passed; 71 files formatted; 38 source files typed; 342 tests collected and passing |
| 2026-11-28 | per-category preview | `preview --date 2026-11-28 --json` on throwaway DB | one message, 10 embeds (8 titled category embeds plus 2 video cards), 20 tiles on whole rows with 10 blank spacers, unchanged thumbnails, 5,950/6,000 embed text, all Discord limits respected |
| 2026-11-28 | homeserver deployment | `hs check`, `hs up daily-intelligence`, `docker ps`, `docker logs` | all compose files valid; container running and healthy with no published ports, bind-mounted data and `restart=unless-stopped`; scheduler started with all collection, prepare, publish, deadline, heartbeat, maintenance and cleanup jobs registered |
| 2026-11-28 | deployment verification | `docker exec` environment probe, `hs doctor`, read-only SQLite query | `DI__PUBLICATION__ENABLED=true`, `TZ=Europe/Lisbon`, webhook set without printing it; doctor lists the stack and its 600 `.env`; only the already confirmed 2026-11-28 edition exists, so startup did not resend it |
| 2026-11-30 | curated feed validation | `validate-feeds --live` | 22 enabled sources, all `ok`, HTTP 200 with a usable feed document, 0 failed |
| 2026-11-30 | final gate | `validate-config`, `ruff check src tests`, `ruff format --check src tests`, `mypy src`, `pytest -q` | configuration `1235cb0f19a7`, 22 sources / 9 categories, publication disabled; all checks passed; 71 files formatted; 38 source files typed; 344 tests passed |
| 2026-11-30 | curation preview | live `collect` then `preview --date 2026-11-30 --json` on a throwaway DB | 22/22 sources collected, 648 articles, 0 failed; one message, 19-char header, 10 embeds (8 titled categories plus 2 video cards), 18 tiles on whole rows where caps were reached, 5,747/6,000 embed text, 2 unchanged YouTube thumbnails, all descriptions within 50 words, all Discord limits respected |
| 2026-11-30 | cleanup schedule | `pytest tests/unit/test_configuration.py tests/integration/test_scheduler.py` | `discord_cleanup_time` validated after publication and before deadline; `discord-cleanup` registered for 07:05 Europe/Lisbon |
| 2026-11-30 | homeserver redeployment | `hs check`, `hs up daily-intelligence`, `docker ps`, `docker logs`, read-only SQLite query | all compose files valid; image rebuilt and container healthy with no published ports and the local `compose.yaml` customizations preserved; scheduler registered all jobs including `discord-cleanup` with next fire 2026-12-01 07:05; startup found today's edition already published and sent/deleted nothing; 2026-11-28/29/30 messages remain `confirmed` |
| 2026-12-04 | digest badges gate | `ruff check src tests`, `ruff format --check src tests`, `mypy src`, `pytest -q` | all checks passed; 71 files formatted; 38 source files typed; 351 tests collected and passing; schema migration 3 drops the unused edition image snapshot |
| 2026-12-04 | digest badges preview | `preview --date 2026-11-28 --json` on a throwaway copy with editions, outbox and history reset | one message, 9 embeds (7 category embeds plus 2 video cards), 20 stories; category embeds carry no thumbnail so the grid keeps full width; every tile carried a `NEW` badge; 2 YouTube thumbnails; 10-embed limit and two-column blank spacers preserved |
| 2026-12-02 | update badge path | `pytest tests/integration/test_editions.py tests/integration/test_repository_articles.py` | sticky `articles.revised_at` is set on a content change, snapshotted as `update`, rendered as an `UPDATE ·` tile prefix, and frozen payload hashes stay identical after live article/history mutation |

| 2026-11-25 | dev image | `docker build --target dev -t daily-intelligence-dev .` | built |
| 2026-11-25 | runtime image | `docker build --target runtime -t daily-intelligence:0.1.0 .` | built |
| 2026-11-25 | non-root | `docker run --rm --entrypoint id daily-intelligence:0.1.0 -u` | `10001` |
| 2026-11-25 | unarmed start | `docker run --read-only --tmpfs /tmp -v ./config:/app/config:ro ... validate-config` | `Configuration OK`, publication disabled |
| 2026-11-25 | container run | `docker run -d ... run` then `healthcheck`, `stats` | status ok, schema 1, 41 sources, WAL files, `app:app` ownership |
| 2026-11-25 | clean shutdown | `docker stop -t 20` | exited 0, volume removed cleanly |

## Open questions for the owner

1. License: none chosen. Add `LICENSE` when decided.
2. Production Discord webhook URL and channel: configured in the server's
   git-ignored `.env`; it was never printed, committed or stored in SQLite.
3. Deployment to the home server: completed on explicit owner authorization;
   the stack runs from `/srv/homeserver/daily-intelligence` and is managed with
   `hs`. The feature branch was not merged to `main` and no tag was created.

## Blockers

- None. Commits are pushed to the `personalnews` remote on
  `feat/daily-intelligence-mvp`; merging to `main`, tagging and deployment remain
  out of scope without explicit authorization.
