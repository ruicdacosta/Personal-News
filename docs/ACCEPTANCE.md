# Acceptance matrix

Contract: `docs/IMPLEMENTATION_SPEC.md`. This matrix records what was actually
verified, not what was merely implemented. Dates are the verification dates.

| # | Requirement | Evidence | Status |
| --- | --- | --- | --- |
| A1 | Python 3.12 runtime | `python:3.12-slim` image; tests report Python 3.12.16 | met |
| A2 | One Docker container via Compose, no inbound ports | `compose.yaml` has one service, no `ports`; image exposes none | met |
| A3 | SQLite on a persistent local volume | named volume `daily-intelligence-data` at `/app/data` | met |
| A4 | `Europe/Lisbon`, 07:00 publication, 12:00 deadline | schedule tests resolve both DST transitions | met |
| A5 | Publication disabled by default | `publication.enabled: false`; unarmed startup test writes no edition | met |
| A6 | No paid service, external AI API or cloud orchestration | dependency and code review; no such client exists | met |
| A7 | No bot gateway, dashboard or inbound listener | no gateway/web server code; container has no ports | met |
| A8 | RSS 2.0, Atom and RSS 1.0 (RDF) parsing | parser fixtures cover all three; RSS 1.0 `dc:date` tested | met |
| A9 | Reject DTD/entity XML | malformed/DTD fixtures assert `ParseError` before parsing | met |
| A10 | SSRF protection on request and redirect | netguard tests cover IPv4/IPv6 private, loopback, link-local, metadata; pinned-IP request test | met |
| A11 | Bounded retries, jitter, `Retry-After`, deadline | HTTP client tests cover retry classes, backoff and deadline stop | met |
| A12 | Conditional GET and `304` success | HTTP and collection tests cover `ETag`/`Last-Modified` and unchanged health | met |
| A13 | Per-source isolation and health tracking | collection tests cover one failing feed among successes | met |
| A14 | URL canonicalisation and provenance | URL/article tests cover tracking removal, ports, signed URLs and date provenance | met |
| A15 | Deterministic classification with bilingual phrases | classification tests cover priors, accents, title/description weights, caps and negatives | met |
| A16 | Dedup: GUID, URL, exact title, fuzzy, TF-IDF | clustering/similarity tests cover every escalation and bounded window | met |
| A17 | Deterministic representative and cluster ids | clustering tests assert repeatable output and representative choice | met |
| A18 | Scoring formula and stored explanations | scoring tests assert components, weights, half-life and rejection reasons | met |
| A19 | Greedy selection with caps, history and diversity fallback | selection tests cover category/source/edition caps, history and recorded fallback; configuration tests lock the shipped even caps and score floor | met |
| A20 | One appearance per story and category per edition | edition tests assert unique story/category snapshots | met |
| A21 | Immutable edition frozen before send | edition tests assert idempotent prepare and immutable snapshots | met |
| A22 | Outbox payload hash verified before delivery | publishing tests cover tampering detection | met |
| A23 | Discord limits and escaping | payload tests cover 2,000/10/25/6,000 limits, one-message per-category embeds with two-column tiles, shared-grid and description-line fallbacks, video thumbnail strip, compact descriptions, escaping and mentions | met |
| A24 | Confirmed delivery never repeated | publishing and scheduler tests cover idempotent restart | met |
| A25 | Ambiguous outcomes never auto-resent | delivery state-machine tests cover timeout/5xx/crash recovery | met |
| A26 | Operator reconciliation | `reconcile-delivery` tests cover confirmed/failed/skipped/retryable | met |
| A27 | Wall-clock scheduling survives DST | `tests/unit/test_schedule.py` covers spring shift, autumn fold and dedupe | met |
| A28 | Startup catch-up coalesces | scheduler tests cover first-run catch-up, fresh restart and stale restart | met |
| A29 | Deadline marks prepared editions missed | scheduler tests cover before/after deadline and no send | met |
| A30 | Per-operation locks | scheduler test holds the collection lock and asserts refusal | met |
| A31 | Retention keeps edition and delivery history by default | maintenance tests prune one article and keep snapshots/outbox | met |
| A32 | Online backup and verified restore | maintenance tests cover integrity, rotation, refusal, invalid files and round trip | met |
| A33 | CLI exit codes and refusals | CLI tests and smoke checks cover config/runtime/health/refusal paths | met |
| A34 | Offline, deterministic tests | 322 tests, no live network or real webhook; injected clock/transport | met |
| A35 | Coverage target 80% for core logic | total 87%; core processing 96–99%, repository 93%, delivery 90% | met |
| A36 | CI: lint, format, types, tests, Docker build | `.github/workflows/ci.yml`; local equivalents pass | met |
| A37 | Hardened container | non-root 10001, read-only rootfs, `no-new-privileges`, cap drop, tmpfs `/tmp` | met |
| A38 | Docker smoke documented | runtime image built; unarmed validate-config, scheduler start/SIGTERM and healthcheck `ok` | met |
| A39 | No secrets in the repository | `.env` ignored; config contains no webhook; tests use fake URLs | met |
| A40 | Explicit authorization for deployment; no merge to `main` or tag | branch `feat/daily-intelligence-mvp` pushed to the `personalnews` remote; homeserver deployment performed with owner authorization; no merge to `main`, no tag | met |
| A41 | Real Discord delivery | deliberately not performed; mock transport only | not tested by design |
| A42 | Live feed inventory | 22 curated feeds verified on 2026-11-30, recorded in `docs/RSS_SOURCES.md` | met (recorded) |
| A43 | Push to GitHub | pushed to the `personalnews` remote on `feat/daily-intelligence-mvp`; no `main` merge or tag | met |
| A44 | License | owner has not chosen one; no license file added | open by owner |
