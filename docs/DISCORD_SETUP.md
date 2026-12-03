# Discord setup

Daily Intelligence sends exactly one message per edition to a single webhook: a
short `# News — <date>` header in the message content, one coloured embed per
category with two-column story tiles (plus a thumbnail strip for the two YouTube
videos), and a small source-health note at the end. It is not a bot, has no gateway connection and
never opens an inbound port. A full bot with slash commands may be added later;
the current delivery contract is webhook-based and keeps that work out of scope.

## Create the webhooks

1. In Discord, open the target channel and choose **Edit Channel → Integrations →
   Webhooks → New Webhook**.
2. Name it, copy the webhook URL, and keep it private.
3. Create a second webhook in a private test channel. Use it for `test-webhook`
   and previews; keep the production channel clean.

Put both URLs in `.env`:

```dotenv
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/...
DISCORD_TEST_WEBHOOK_URL=https://discord.com/api/webhooks/...
```

```bash
chmod 600 .env
```

Never commit `.env`, paste a webhook in chat or add it to `config/*.yaml`. The
loader rejects anything that is not a Discord webhook URL and rejects identical
test and production URLs.

## Validate before sending

```bash
docker compose run --rm daily-intelligence validate-config
```

The output must show `publication: disabled (safe)` until you are ready to arm.
It reports whether each webhook resolved, without printing the URL.

Collect real feed data:

```bash
docker compose run --rm daily-intelligence collect
```

Render the digest locally without sending anything:

```bash
docker compose run --rm daily-intelligence preview
docker compose run --rm daily-intelligence preview --date 2026-11-27
```

Preview may refresh derived processing state, but it never writes an edition,
delivery history or outbox row.

## Test the webhook

```bash
docker compose run --rm daily-intelligence test-webhook --confirm
```

This sends exactly one message to `DISCORD_TEST_WEBHOOK_URL`. It refuses to run
without `--confirm`, and it refuses if the test webhook is missing or identical
to production.

## Arm scheduled publication

Both conditions are required:

1. `publication.enabled: true` in `config/settings.yaml`, or
   `DI__PUBLICATION__ENABLED=true` in `.env`.
2. A production webhook resolves from `DISCORD_WEBHOOK_URL` or
   `publication.discord.webhook_file`.

```bash
docker compose up -d --force-recreate
docker compose run --rm daily-intelligence validate-config
```

An armed install prepares at 06:55 and publishes at 07:00 Lisbon time. An
unarmed install never freezes an edition or writes delivery history, even if a
webhook happens to be present.

## Manual publish

A manual publish still requires `--confirm`:

```bash
docker compose run --rm daily-intelligence show-edition 2026-11-27
docker compose run --rm daily-intelligence publish --date 2026-11-27 --confirm
```

A confirmed delivery is never repeated. Publishing the same date again is
refused.

## Recover an uncertain delivery

If the process crashes or a response is uncertain, the message is marked
`ambiguous` and is never resent automatically. Inspect the Discord channel, then
record the decision:

```bash
docker compose exec daily-intelligence healthcheck
docker compose run --rm daily-intelligence reconcile-delivery MESSAGE_ID --status confirmed
docker compose run --rm daily-intelligence reconcile-delivery MESSAGE_ID --status failed
```

`healthcheck` reports the number of ambiguous messages. `show-edition` shows the
edition state and message states.

## Automatic message cleanup

The webhook can delete only messages it created. A daily job (`discord-cleanup`,
07:05 Lisbon time, just after publication) deletes this webhook's confirmed digest
messages older than `publication.discord.message_retention_days` (shipped value 1).
Each deletion is
recorded locally as `deleted`; a 404 means the message was already removed and is
treated as success. Nothing else in the channel is touched.

```bash
# See what would be deleted, without deleting anything.
docker compose run --rm daily-intelligence cleanup-messages --dry-run

# Actually delete the eligible messages.
docker compose run --rm daily-intelligence cleanup-messages --confirm
```

Either `--dry-run` or `--confirm` is required. The scheduled job never deletes
anything when publication is unarmed or no production webhook resolves.

## Message layout

- Header: `# News — <local date>` only; the counts, edition ID and verbose source
  line were removed. A small note at the end reads `DI · N healthy · M failed`.
- One message per edition. Preferred layout: one coloured embed per non-empty
  category, with inline story tiles — two per row on desktop. Invisible blank
  fields fill Discord's third inline slot. Each category embed may carry the lead
  story's safe image as a thumbnail; a category with no image simply omits it.
  Story tiles and video cards start with a `NEW` or `UPDATE` badge. YouTube stories
  use a small thumbnail strip after the category embeds and are never duplicated.
  When the edition cannot fit the embed, field or text budget, the builder shortens
  metadata, then tries a shared grid, then falls back to one embed per category
  with continuation lines in the message content.
- Each tile: short category tag, clickable headline, source, age, absolute
  timestamp, compact fifty-word description, preprint marker where relevant, and
  alternate-source links when the message fits.
- Limits: 2,000 characters per message, 10 embeds per message, 25 fields per
  embed and 6,000 characters of embed text per message. Discord controls the exact
  tile width and may stack fields on mobile. Overflow categories move into the
  message content instead of creating additional notifications.
- `allowed_mentions` is always disabled; feed text is escaped, never interpreted
  as Markdown or instructions.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| `publication is disabled` | `publication.enabled` and the webhook are both required |
| `no production webhook` | `.env` is loaded by Compose; run `validate-config` |
| test and production identical | create a separate test webhook |
| message stays `ambiguous` | inspect the channel, then `reconcile-delivery` |
| edition `missed` | it passed the 12:00 deadline; publish manually only if deliberate |
| no category messages | the category had no stories above threshold; empty categories are omitted |
