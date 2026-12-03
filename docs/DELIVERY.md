# Edition delivery

This document describes how a ranked selection becomes an immutable edition and
how that edition reaches Discord. The contract is
`docs/IMPLEMENTATION_SPEC.md` §10; the ranking pipeline is documented in
`docs/RANKING_ALGORITHM.md`.

## Freezing an edition

`EditionService.prepare()` runs the processing pipeline once, then writes:

- one `editions` row, unique per `(destination_alias, edition_date)`;
- one `edition_articles` snapshot per selected story (title, original URL, source
  name, publication time, excerpt, language, preprint flag, alternate links);
- one `story_history` row per selected story, used by later history suppression;
- the complete `delivery_messages` outbox, including payload JSON and hash.

The edition id is `YYYY-MM-DD-<first 8 hex of sha256(alias|date)>`, so the same
destination and date always produce the same id. Preparing the same date twice
returns the existing edition instead of recomputing it. A restart cannot change
what is about to be sent.

Preview is deliberately different: it renders a transient edition and does not
write `editions`, `edition_articles`, `story_history` or `delivery_messages`. It
may refresh derived processing state (classifications, scores, clusters), which
is not delivery history.

## Payloads

One message carries the whole edition. The header (`# News — <local date>`) lives
in the message content. The preferred layout is one coloured embed per non-empty
category, each holding an inline field grid: one story per tile, two tiles per row
on desktop. Invisible blank fields fill Discord's third inline slot, so the tiles
read as pairs; each category is already visually separate because it owns an embed.
Shipped per-category caps are even (two or four stories), so every theme fills
whole rows without a gap. Each category embed may carry the lead story's safe
image as a thumbnail, and each tile carries a `NEW` or `UPDATE` badge, a short
category tag, clickable headline, compact (fifty-word) description with source and
age, and an absolute timestamp. YouTube stories use a small strip of thumbnail cards after the category
embeds and are never duplicated. When the edition does not fit the 10-embed,
25-field-per-embed or 6,000-character embed-text budget, the builder first tries
shorter styles, then a shared two-column grid, then one embed per category with
description lines (a category may split into continuation embeds with a `(cont.)`
suffix when a single description would exceed the embed description limit), with
the earliest categories overflowing into the message content rather than becoming
extra notifications. Every non-empty category
keeps its own embed section, even in fallback layouts. Age labels are measured from
the edition preparation time, except for a backdated edition whose newest selected
article was published later — there the newest publication time is used so ages
never go negative. A footer on the last embed — or a trailing content line when
there are no embeds — carries the small source-health note
(`DI · N healthy · M failed`). Discord controls the exact tile width and may stack
inline fields on mobile.

Enforced limits:

| Limit | Value |
| --- | --- |
| content | 2,000 characters |
| embeds per message | 10 |
| fields per embed | 25 |
| embed text per message | 6,000 characters |
| embed title | 256 characters |
| embed description | 4,096 characters |
| field value | 1,024 characters |
| footer | 2,048 characters |

Every payload sets `allowed_mentions: {"parse": []}`. Feed text is Markdown
escaped, whitespace-collapsed and truncated. Only `http`/`https` URLs without
credentials are rendered as links; unsafe URLs are omitted. The webhook is called
with `wait=true` so Discord returns the created message id.

The payload JSON is hashed with SHA-256 over canonical JSON. The outbox stores
both, and publishing verifies the stored payload against the stored hash before
sending. Changing configuration after an edition is frozen does not rewrite its
payloads.

## Delivery states

Message states:

```
pending ──> sending ──> confirmed ──> deleted (retention cleanup)
              │
              ├──> retryable ──> sending (bounded retries)
              ├──> ambiguous  (never resent automatically)
              └──> failed     (terminal; operator decision needed)
skipped                          (operator decision)
```

Edition states: `prepared`, `publishing`, `published`, `partial`, `failed`,
`missed`.

`sending` is persisted **before** the HTTP call. If the process dies during a
send, startup recovery marks the message `ambiguous`; it is never resent
automatically. The same applies to a read timeout, a lost response or an
uncertain `5xx` (500, 502, 503, 504).

Outcome classification:

| Observation | Outcome |
| --- | --- |
| `2xx` | `confirmed` |
| `429` | `retryable`, honouring `Retry-After` |
| connect failure / connect timeout / pool timeout | `retryable` (request not sent) |
| 500, 502, 503, 504 | `ambiguous` |
| other `5xx` | `retryable` |
| `408` | `ambiguous` |
| other `4xx` | `failed` |
| read/write/protocol error, other timeout | `ambiguous` |

Retries use deterministic exponential backoff with deterministic jitter derived
from the message id and attempt number. They are bounded by
`publication.discord.max_retries` and, in scheduled use, by the recovery
deadline. Retryable exhaustion becomes `failed`.

Exactly-once delivery is impossible with Discord webhooks and is not claimed.
The outbox makes duplicates detectable and ambiguous outcomes explicit.

## Commands

```bash
# Render a digest locally. No edition or outbox rows are written.
python -m daily_intelligence preview --date 2026-11-25

# Deliver a prepared edition. Requires an armed publication and --confirm.
python -m daily_intelligence publish --date 2026-11-25 --confirm

# Send one harmless message to the *test* webhook only.
python -m daily_intelligence test-webhook --confirm

# Inspect the frozen edition and its outbox state.
python -m daily_intelligence show-edition 2026-11-25

# Record an operator decision for one message.
python -m daily_intelligence reconcile-delivery MESSAGE_ID --status confirmed
```

`reconcile-delivery` accepts `confirmed`, `failed`, `skipped` or `retryable`. It
records an audit row in `delivery_attempts` and recomputes the edition state. Use
it when Discord shows a message that the outbox still calls `ambiguous`, or when
a message was rejected and should be retried later.

`publish` refuses to run without `--confirm`, refuses an unarmed publication,
refuses a missing production webhook and refuses to repeat an edition that is
already `published`. `test-webhook` only ever uses
`publication.discord.test_webhook_env`; the production URL is never used.

## Message retention

Discord webhooks can delete only messages they created. The cleanup pass selects
rows in state `confirmed` with a `sent_at` (or `created_at` fallback) older than
`publication.discord.message_retention_days` (shipped value 1), calls
`DELETE /webhooks/<id>/<token>/messages/<message_id>` for each, and marks a
successful deletion `deleted` in the outbox. A 404 is treated as confirmed (the
message is already gone); a failed deletion leaves the row `confirmed` so a later
pass retries it. No other Discord content is touched.

```bash
# Report what would be deleted, without deleting anything.
python -m daily_intelligence cleanup-messages --dry-run

# Actually delete the eligible messages.
python -m daily_intelligence cleanup-messages --confirm
```

`cleanup-messages` refuses to run without `--dry-run` or `--confirm`. The
scheduled `discord-cleanup` job runs at `scheduler.discord_cleanup_time` (07:05
Lisbon time, just after publication) under the `maintenance` lock; it requires a
production webhook and skips silently when none is configured.
Deletion outcomes are classified like sends: connect failures and `429` are
retryable, uncertain `5xx` are ambiguous, and only success/404 marks `deleted`.

## Recovery

On startup `PublishingService.recover_startup()`:

1. marks every `sending` message `ambiguous`;
2. finalizes editions left in `publishing`.

No message is sent by recovery itself. Phase 4 provides the recovery primitives;
phase 5 adds the scheduled path, including the rule that a restart before the
recovery deadline may deliver today's armed edition while a restart at or after
12:00 records it as missed and sends nothing automatically.
