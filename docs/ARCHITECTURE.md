# Architecture

Daily Intelligence is one Python process and one SQLite database. The scheduler
owns periodic work; every other command is a short-lived operator action against
the same database. There is no web server, no message broker and no inbound port.

```
feeds
  │  bounded HTTP fetch (SSRF checks, retries, conditional GET)
  ▼
collectors/feed.py       safe RSS/Atom/RDF parsing
  ▼
processing/articles.py   canonical URL, hashes, timestamps, dedupe per feed
  ▼
SQLite                   articles, occurrences, source health, runs
  ▼
processing/classification.py  category priors + bilingual phrase evidence
processing/clustering.py      GUID/URL/title/fuzzy/TF-IDF story clusters
processing/scoring.py         relevance, freshness, source, interest, novelty
processing/selection.py       greedy, capped, history-aware selection
  ▼
services/editions.py     immutable edition + story snapshots + outbox
  ▼
publishers/discord.py    edition digest payloads (one message, one embed per category with two-column inline tiles, video thumbnail strip and grid/description fallbacks), Markdown escaping, limits
services/publishing.py   durable delivery state machine and retries
  ▼
Discord webhook
```

## Modules

| Path | Responsibility |
| --- | --- |
| `configuration.py` | load and validate the five YAML files, apply environment overrides, resolve secrets, compute the config fingerprint |
| `database/db.py` | connection policy (WAL, foreign keys, busy timeout), transactional migrations, online backup/restore |
| `database/repository.py` | all SQL: sources, health, articles, occurrences, categories, scores, clusters, history, runs, editions, outbox, state |
| `collectors/http.py` | `httpx` client with DNS pinning, redirect validation, size caps, retries, `ETag`/`Last-Modified` |
| `collectors/feed.py` | DTD/entity rejection, `feedparser` parsing, entry extraction |
| `collectors/service.py` | worker pool, per-source isolation, deadline enforcement, normalisation on the main thread |
| `processing/` | text/URL normalisation, classification, TF-IDF similarity, clustering, scoring, selection |
| `services/processing.py` | persist classification, scores and clusters for the current window |
| `services/editions.py` | freeze an edition, snapshots, history and outbox; preview without side effects on delivery |
| `services/publishing.py` | send frozen payloads, classify outcomes, retry, recover interrupted sends, reconcile |
| `services/schedule.py` | Lisbon wall-clock slots and DST-safe instant resolution |
| `services/scheduler.py` | startup reconciliation, APScheduler wiring, armed-only prepare/publish, heartbeat |
| `services/maintenance.py` | retention, backup rotation, verified restore |
| `utils/` | clock abstraction, file locks, URL safety, redaction, UTC/timezone helpers |
| `cli.py` | `argparse` commands and stable exit codes |

## Data model

| Table | Purpose |
| --- | --- |
| `sources`, `source_health` | configured feeds and per-feed `ETag`, failures, successes |
| `articles` | one row per canonical story, first/last seen, publication provenance, image URL and sticky `revised_at` |
| `article_occurrences` | source-scoped GUID, original link/title/summary, content hash, revision flag |
| `article_categories` | accepted/rejected category decisions with matched terms |
| `article_scores` | per-category components, total score and reasons |
| `story_clusters`, `cluster_members` | derived story groups and evidence; replaced each processing run |
| `story_history` | fingerprints already published, used for the 7-day suppression window |
| `collection_runs` | one row per collection cycle, used for startup catch-up and stats |
| `editions`, `edition_articles` | immutable edition metadata and per-story snapshots, including image URL and badge |
| `delivery_messages`, `delivery_attempts` | canonical payloads, hashes, states and audit trail |
| `operational_state` | scheduler and maintenance timestamps |
| `schema_migrations` | applied migration versions and checksums |

All timestamps are UTC ISO-8601 with `Z`. The local edition date is stored
separately as `TEXT` so it does not change across DST.

## Edition state machine

```
prepared ──> publishing ──> published
    │             │
    │             ├──> partial  (some confirmed, some retryable/failed/ambiguous)
    │             └──> failed
    └──> missed   (recovery deadline passed before any send)
```

An edition is frozen once. Its payloads are stored in `delivery_messages` before
the first send and verified against `payload_hash` at delivery time.

## Delivery state machine

```
pending ──> sending ──> confirmed
               │
               ├──> retryable  (connect error, 429; retried with backoff)
               ├──> failed     (other 4xx)
               └──> ambiguous  (uncertain 5xx, timeout, lost response, crash)
```

`sending` is persisted before the HTTP call. `ambiguous` is terminal for the
scheduler: it is never auto-resent and requires `reconcile-delivery`.

## Scheduling

- Collection every 180 minutes from Lisbon midnight, plus 06:45.
- Preparation at 06:55; publication at 07:00; recovery deadline at 12:00.
- `wall_clock` mode requires the interval to divide 1440; `elapsed` mode uses an
  APScheduler `IntervalTrigger`.
- Slots are resolved through `zoneinfo` and deduplicated by instant. Spring
  transitions shift nonexistent local times forward; autumn transitions take the
  first occurrence (`fold=0`).
- APScheduler uses an in-memory job store. Jobs are rebuilt from configuration on
  every start; operational state lives in SQLite.
- Each job opens a short-lived SQLite connection because APScheduler runs jobs on
  worker threads. SQLite connections never cross threads.
- Each workflow takes a per-operation file lock. No lock is held for the
  scheduler's lifetime.

## Determinism and injection

Ranking and selection are deterministic for the same database state,
configuration and clock. The only randomness is jitter in retry backoff, derived
from the message id and attempt number so tests remain reproducible.

Clock, HTTP transport and publisher are injected at service boundaries. Importing
any module performs no I/O. Collection workers only fetch and parse; the main
thread normalises, persists and updates source health, which keeps SQLite access
on one thread.

## Failure boundaries

- One bad feed cannot fail a collection cycle; its error is recorded in
  `source_health` and the run summary.
- HTTP happens outside database transactions.
- The cycle deadline is cooperative and monotonic: no new request starts after
  it, retries stop, and each request has its own transport timeout.
- A crash during send leaves `sending` rows; the next startup marks them
  `ambiguous`.
- A crash after freezing an edition leaves an immutable edition and outbox that
  can be resumed without rebuilding payloads.
- A missed deadline marks the edition `missed`; the scheduler does not send it
  late.
