# Configuration

Five YAML files under `config/` define the application. Secrets never live there.
The directory is resolved from `--config-dir`, then `DI_CONFIG_DIR`, then
`/app/config`.

## Precedence

```
built-in defaults  <  config/*.yaml  <  environment
```

- `settings.yaml` is fully overridable with `DI__SECTION__KEY`, for example
  `DI__PUBLICATION__ENABLED=true`.
- Nested keys use double underscores: `DI__RANKING__THRESHOLDS__MIN_SCORE=61`.
- `DI_DATABASE_PATH` is a convenience alias for
  `DI__STORAGE__DATABASE_PATH`.
- Values are parsed as YAML scalars, so `true`, `120` and `null` keep their types.
- Feed, category and interest lists are file-only. Ranking is a nested mapping and
  may be overridden through the environment.
- Unknown keys are rejected (`extra="forbid"`), so a typo fails at startup rather
  than being silently ignored.

The configuration fingerprint (`config.version`) is a 12-character SHA-256 over
the effective settings, sources (excluding verification metadata), categories,
interests and ranking. It is stored on derived rows so an edition can be traced
to the rules that produced it.

## Secrets

Webhook URLs come only from the environment or a mounted file:

| Setting | Default env var | Default file |
| --- | --- | --- |
| production webhook | `DISCORD_WEBHOOK_URL` | none |
| test webhook | `DISCORD_TEST_WEBHOOK_URL` | none |

Set `publication.discord.webhook_file` / `test_webhook_file` to read from a file
instead. If both an env var and a file are set they must agree. The test and
production URLs must differ. A URL must match
`https://discord.com/api/webhooks/<id>/<token>` (including `ptb`/`canary`).
Secrets are never logged, never stored in SQLite and never included in
`validate-config --json`.

## `settings.yaml`

### `app`

| Key | Default | Notes |
| --- | --- | --- |
| `name` | `Daily Intelligence` | display name |
| `timezone` | `Europe/Lisbon` | IANA zone; validated with `zoneinfo` |
| `language` | `en` | `en` or `pt` |

### `scheduler`

| Key | Default | Notes |
| --- | --- | --- |
| `collection_interval_minutes` | `180` | 15–1440; must divide 1440 in wall-clock mode |
| `collection_mode` | `wall_clock` | `wall_clock` or `elapsed` |
| `pre_collection_time` | `06:45` | extra local collection |
| `preparation_time` | `06:55` | must be between pre-collection and publication |
| `publication_time` | `07:00` | local delivery time |
| `discord_cleanup_time` | `07:05` | must be after publication and at or before recovery deadline |
| `recovery_deadline` | `12:00` | must be after publication; exclusive |
| `startup_catchup_max_age_minutes` | `240` | skip catch-up if the last run is newer |
| `misfire_grace_seconds` | `900` | APScheduler grace window |
| `shutdown_grace_seconds` | `30` | documented stop budget |

### `publication`

| Key | Default | Notes |
| --- | --- | --- |
| `enabled` | `false` | scheduled prepare/publish require `true` **and** a webhook |
| `destination` | `discord` | only Discord in 0.1.0 |
| `destination_alias` | `primary` | part of edition uniqueness; changing it starts a new history |
| `max_articles_per_category` | `4` | ceiling, never a quota; kept even to fill two-tile rows |
| `max_daily_articles` | `32` | ceiling |
| `include_images` | `true` | add a category thumbnail from the lead story that has a safe image; set `false` to omit them |

### `publication.discord`

| Key | Default | Notes |
| --- | --- | --- |
| `webhook_env` | `DISCORD_WEBHOOK_URL` | production secret variable |
| `webhook_file` | `null` | optional secret file |
| `test_webhook_env` | `DISCORD_TEST_WEBHOOK_URL` | test secret variable |
| `test_webhook_file` | `null` | optional secret file |
| `username` | `Daily Intelligence` | webhook display name |
| `request_timeout_seconds` | `15` | per HTTP request |
| `max_retries` | `4` | 0–10 |
| `retry_base_seconds` | `2` | exponential base |
| `retry_max_seconds` | `60` | must be ≥ base |
| `message_delay_seconds` | `1` | pause between delivered messages (the digest is one message) |
| `footer_prefix` | `DI` | footer label |
| `message_retention_days` | `1` | delete this webhook's own digest messages after this many days |

### `collection`

| Key | Default | Notes |
| --- | --- | --- |
| `max_workers` | `4` | 1–16 |
| `max_per_host` | `2` | must not exceed workers |
| `connect_timeout_seconds` | `10` | must not exceed request timeout |
| `request_timeout_seconds` | `20` | per request |
| `cycle_deadline_seconds` | `300` | whole-cycle monotonic budget |
| `max_retries` | `3` | 0–8 |
| `retry_base_seconds` | `1` | jittered exponential |
| `max_retry_after_seconds` | `120` | cap for `Retry-After` |
| `max_response_bytes` | `5242880` | after decompression |
| `max_redirects` | `5` | each hop revalidated |
| `max_entries_per_feed` | `100` | entry cap |
| `user_agent` | project URL | descriptive UA |
| `allow_http` | `false` | plain HTTP is refused by default |
| `future_tolerance_hours` | `2` | reject implausible future dates |

### `storage`

| Key | Default | Notes |
| --- | --- | --- |
| `database_path` | `/app/data/news.sqlite3` | must be on the writable volume |
| `article_retention_days` | `90` | raw articles/history/runs |
| `edition_retention_days` | `null` | `null` keeps editions forever |
| `backup_dir` | `/app/data/backups` | same volume recommended |
| `backup_retention` | `7` | keep the newest N snapshots |
| `busy_timeout_ms` | `5000` | SQLite lock wait |
| `lock_timeout_seconds` | `30` | advisory workflow lock wait |

### `translation`

| Key | Default | Notes |
| --- | --- | --- |
| `provider` | `none` | only `none` in 0.1.0 |
| `target_language` | `en` | only `en` |

### `logging`

| Key | Default | Notes |
| --- | --- | --- |
| `level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `format` | `json` | `json` or `text`; credentials are redacted |

## `feeds.yaml`

```yaml
sources:
  - id: bbc_world
    name: BBC News — World
    url: https://feeds.bbci.co.uk/news/world/rss.xml
    homepage: https://www.bbc.co.uk/news/world
    categories: [international]
    language: en
    type: journalism
    weight: 0.85
    enabled: true
    verification: {status: verified, checked_at: "2026-11-25", http_status: 200, entry_count: 32}
```

- `id` must match `^[a-z0-9][a-z0-9_]{1,63}$` and be unique.
- `categories` must reference known categories; a source may feed several.
- `weight` is editorial preference (`Q`), never a truth rating.
- `type` is one of `journalism`, `institution`, `research`, `aggregator`,
  `vendor`, `blog`.
- `verification` is provenance only and does not affect ranking.

## `categories.yaml`

Each category defines display order, colour, priority, caps, age limit, freshness
half-life, source prior, description, positive keywords and negative keywords.
`max_articles`, `min_score` and `max_per_source` fall back to global defaults when
`null`. A category cannot set `max_articles` above
`publication.max_articles_per_category`. Every enabled category must have at least
one enabled source. Shipped caps are even so a theme fills whole two-tile rows:
International 2, Portugal 4, Politics 2, AI 2, Robotics 4, Energy 2, Scientific 2,
Football 2 and Video Picks 2. Caps are ceilings, not quotas.

## `interests.yaml`

`interests` are weighted phrases (optional category restriction) that contribute
the `P` component. `exclusions` are phrases that reject a story outright. Interest
alone cannot make an off-topic article eligible.

## `ranking.yaml`

`weights` (relevance, freshness, source quality, interest, novelty) are normalised
to sum to 1. `thresholds` set the minimum total score (shipped `min_score: 40`, low
enough to reach the even category caps) and relevance, plus the negative-match limit.
`dedupe` controls fuzzy/TF-IDF thresholds, the comparison
window, candidate cap and vector weights. `history.suppression_days` controls the
repeat window. `selection` controls per-source diversity and tie-breaking.

See `docs/RANKING_ALGORITHM.md` for the formulas.

## Validation examples

```bash
docker compose run --rm daily-intelligence validate-config
docker compose run --rm daily-intelligence validate-config --json
```

The command exits non-zero for invalid YAML, unknown keys, unknown categories,
duplicate ids, an empty enabled category, an interval that cannot align to
midnight, or publication enabled without a production webhook.
