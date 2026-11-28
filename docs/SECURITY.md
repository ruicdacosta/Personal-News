# Security

Daily Intelligence is a small self-hosted service with two external dependencies:
untrusted feed content and a Discord webhook. It has no inbound listener, no bot
token, no user accounts and no web UI.

## Assets

| Asset | Why it matters |
| --- | --- |
| Discord webhook URL | anyone holding it can post to the channel |
| SQLite database | article history, editions, delivery state |
| `.env` / mounted secret files | webhook credentials |
| Host and home network | the collector makes outbound requests |
| Integrity of published editions | a forged or duplicated digest is a trust problem |

## Trust boundaries

1. **Feed bytes → parser.** Everything from a feed is untrusted data. It is never
   executed, never treated as instructions and never rendered as raw Markdown.
2. **Parser → SQLite.** Values are parameterised; no feed text is interpolated into
   SQL.
3. **SQLite → Discord payload.** Titles, excerpts, source names and language
   labels are escaped before they enter Discord Markdown.
4. **Operator → CLI.** Destructive operations require explicit flags
   (`publish --confirm`, `restore --confirm`).
5. **Container → host.** The container is non-root, has no ports and a read-only
   root filesystem.

## Controls

### SSRF and outbound requests

- URL scheme, host, port and every resolved address are checked before each
  request and each redirect.
- Private, loopback, link-local, reserved, multicast and cloud-metadata ranges are
  blocked for IPv4 and IPv6.
- The request is sent to the validated IP literal with the original `Host` header
  and TLS SNI, which closes the DNS-rebinding window between resolution and
  connection.
- Redirects are followed manually, bounded, and revalidated at every hop.
- Credentials are never forwarded across redirects.
- TLS verification is always on. Plain HTTP is refused unless `allow_http: true`.
- Article pages, images and PDFs are never fetched.

### XML and text handling

- Documents declaring a DTD or entity definition are rejected before parsing.
- `feedparser` output is normalised; field lengths are bounded.
- HTML is reduced to plain text, Unicode is normalised, and external text is
  treated as data.
- Discord Markdown is escaped and `allowed_mentions: {"parse": []}` is always set,
  so feed content cannot ping users or roles.
- URLs placed in messages are validated and length-bounded.

### SQLite

- Parameterised SQL only. The one interpolated `PRAGMA busy_timeout` value is
  cast to `int` first.
- WAL, foreign keys and an explicit busy timeout are enabled.
- Migrations are checksum-verified; applied migrations are never edited.
- Backups use the online backup API, not a file copy of a live WAL database.
- Restore verifies integrity and schema first, refuses the live database path and
  requires `--confirm`.

### Secrets

- Webhook URLs come only from the environment or a mounted file, never from
  tracked YAML.
- A file and an environment variable may not disagree.
- Test and production webhooks must differ.
- The logging formatter redacts webhook URLs and tokens.
- `validate-config` reports whether secrets resolved, never their values.
- Secrets are never written to SQLite or to edition payloads.

### Delivery integrity

- The outbox stores canonical payload JSON plus a SHA-256 hash.
- Publishing verifies the stored payload against the stored hash instead of
  rebuilding it from current configuration.
- A confirmed delivery is never repeated.
- Ambiguous outcomes are never auto-resent; an operator must reconcile them.
- `sending` is persisted before the HTTP call, so a crash is detectable.

### Container

- Non-root UID/GID `10001`.
- `read_only: true` root filesystem, with a small `/tmp` tmpfs.
- `no-new-privileges: true` and all capabilities dropped.
- `init: true`, bounded stop grace period, log rotation.
- No published ports and no Docker socket.
- Config mounted read-only; only the data volume is writable.

## Residual risks

- **Webhook as bearer secret.** Anyone with the URL can post. Treat it like a
  password; rotate it in Discord if it leaks.
- **Cross-language duplication.** Clustering is documented as not solving
  translation-equivalent stories across languages.
- **Editorial weight.** Source `weight` is a preference for usefulness and
  metadata quality, not a claim of factual reliability.
- **Feed availability and quality.** A publisher can change or break a feed;
  health data records it, but content accuracy is outside this service.
- **No exactly-once delivery.** Discord webhooks cannot guarantee it. The design
  prefers a possible missed message (ambiguous) over a duplicate.
- **Local host trust.** Anyone who can run `docker compose` or edit `.env` on the
  host controls publication. Host access is the real security boundary.
- **Dependency vulnerabilities.** Dependencies are pinned in lock files; image
  rebuilds and dependency review remain an operator task.

## Operator checklist

- Keep `.env` mode `600` and out of version control.
- Use a private Discord channel for the test webhook.
- Leave publication disabled until a real preview is verified.
- Take a backup before upgrades and before a restore.
- Monitor `healthcheck`; investigate `unhealthy` and ambiguous messages.
- Do not publish the data volume or `.env` to a backup service you do not trust.
