# Handoff

State of the MVP at the end of phase 7. The implementation is complete and
verified locally; deployment, push, license and a real Discord send remain owner
actions.

## What is ready

| Area | State |
| --- | --- |
| Collection | bounded SSRF-resistant HTTP, RSS/Atom/RDF parsing, health tracking, 43 verified feeds |
| Processing | deterministic classification, clustering, scoring, selection with explanations |
| Editions | immutable per-day editions, snapshots, history and outbox |
| Delivery | One-message Discord payloads, compact descriptions, retries, ambiguity handling, reconciliation, crash recovery |
| Scheduling | Lisbon wall-clock jobs, DST handling, startup catch-up, deadline marking |
| Maintenance | retention, online backup, verified restore, per-operation locks |
| Operations | CLI, healthcheck, structured logs, Docker/Compose hardening |
| Docs | specification, architecture, install, configuration, Discord, security, runbook, backup, acceptance matrix, test report |

Gate evidence is in `docs/IMPLEMENTATION_STATUS.md` and
`docs/TEST_REPORT.md`. The requirement-by-requirement matrix is
`docs/ACCEPTANCE.md`.

## What was deliberately not done

1. **No push to GitHub.** The branch `feat/daily-intelligence-mvp` is local until
   the owner adds `~/.ssh/personal_news_deploy.pub` as a write-enabled deploy
   key.
2. **No merge to `main` and no tags.** Only the feature branch was created.
3. **No deployment to the owner's server.**
4. **No real Discord message.** All delivery tests use `httpx.MockTransport` and
   fake webhook URLs.
5. **No license file.** The owner has not chosen one; the repository must be
   treated as all rights reserved until then.
6. **No Discord bot.** The owner asked about a full bot with several commands. The
   implemented decision is to keep the webhook-only delivery and review a bot only if
   the command surface is still wanted after the single-message digest is stable.

## Next steps for the owner

### 1. Enable push

Add the public key `~/.ssh/personal_news_deploy.pub` to the repository's deploy
keys with **Allow write access**, then:

```bash
cd Personal-News
git remote add personalnews github-personalnews:ruicdacosta/Personal-News.git
git push -u personalnews feat/daily-intelligence-mvp
```

Do not force-push, merge to `main` or tag a release without deciding to.

### 2. Choose a license

Add `LICENSE` with the chosen terms and update the README license section. This
is intentionally not chosen by the implementer.

### 3. Configure Discord

```bash
cp .env.example .env
chmod 600 .env
# edit DISCORD_WEBHOOK_URL and DISCORD_TEST_WEBHOOK_URL privately
docker compose run --rm daily-intelligence validate-config
docker compose run --rm daily-intelligence collect
docker compose run --rm daily-intelligence preview
docker compose run --rm daily-intelligence test-webhook --confirm
```

See `docs/DISCORD_SETUP.md`.

### 4. Arm publication

Set `publication.enabled: true` in `config/settings.yaml` or
`DI__PUBLICATION__ENABLED=true` in `.env`, then:

```bash
docker compose up -d --force-recreate
docker compose run --rm daily-intelligence validate-config
```

Publication also requires a production webhook. An unarmed install never freezes
an edition or writes delivery history.

### 5. Deploy

```bash
docker compose build
docker compose up -d
docker compose logs -f daily-intelligence
docker compose exec daily-intelligence healthcheck
```

See `docs/INSTALLATION.md` and `docs/OPERATIONS.md`.

### 6. Backups

```bash
docker compose exec daily-intelligence backup
docker compose exec daily-intelligence cleanup --dry-run
```

See `docs/BACKUP_RESTORE.md`.

## Verification snapshot

| Check | Result |
| --- | --- |
| `ruff check src tests` | all checks passed |
| `ruff format --check src tests` | 71 files formatted |
| `mypy src` | 38 source files clean |
| `pytest` | 322 passed |
| Coverage | 87% total |
| Runtime image | non-root 10001, no exposed ports, hardened smoke passed |
| Scheduler smoke | started, registered jobs, skipped fresh-data catch-up, clean SIGTERM |
| Healthcheck smoke | `status: ok` |

Reproduce with the commands in `docs/DEVELOPMENT.md` and
`docs/TEST_REPORT.md`.

## Known limitations

- Discord webhooks cannot provide exactly-once delivery. Ambiguous outcomes are
  never auto-resent; an operator reconciles them.
- Cross-language duplicate detection is not solved.
- Source weight is editorial preference, not a truth rating.
- Translation is off; original-language text may appear with a language label.
- Live feed endpoints can change; `validate-feeds --live` is a manual check.
- The scheduler is a single process. Do not run two writable replicas against one
  SQLite volume.
- Dependencies are pinned but not continuously audited; rebuild and review
  regularly.

## Repository map

| Path | Contents |
| --- | --- |
| `src/daily_intelligence/` | application package |
| `config/` | YAML configuration, no secrets |
| `tests/` | offline unit and integration tests |
| `docs/` | specification, architecture, operations, handoff |
| `Dockerfile`, `compose.yaml` | hardened single-container deployment |
| `.github/workflows/ci.yml` | lint, format, types, tests, coverage, Docker smoke |

## Commit history

The work is split into one commit per green milestone: baseline docs, foundation,
collection, processing, editions/delivery, scheduler/maintenance, and the final
documentation/security pass. See `git log --oneline`.
