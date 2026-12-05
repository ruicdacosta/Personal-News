# RSS/Atom source inventory

This document records the feed endpoints shipped in `config/feeds.yaml`, how they
were verified, and which candidates were rejected. It is evidence, not a
guarantee: publishers change, move and retire feeds without notice.

- Verification date: **2026-11-30**
- User-Agent used for every probe:
  `DailyIntelligence/0.1 (+https://github.com/ruicdacosta/Personal-News)`
- Enabled sources: **22**
- Method: one `GET` per candidate with redirects followed, a 20 s timeout and an
  8 MB cap. A candidate counted as usable only when the response body was an
  actual RSS, Atom or RDF document (root element `<rss>`, `<feed>` or
  `<rdf:RDF>`), not merely HTTP 200. The entry count is a snapshot from that
  moment.

Entry counts are stored next to each source in `config/feeds.yaml`
(`verification.entry_count`) and reflect the 2026-11-30 live validation pass. They
are not used by ranking or selection.

The digest does not download article pages or images. Each entry's image URL is
taken from the feed itself, in order: `media:content`, `media:thumbnail`, an
image enclosure, then the first `<img src>` in the summary/content HTML. Relative
URLs are resolved against the entry link and only safe `http(s)` URLs are
stored. Image URLs are metadata only: the digest does not render category
thumbnails because they squeeze the two-column grid.

The inventory was curated down from 44 sources on 2026-11-30: established outlets
now supply International, Portugal, Politics and Football, while a smaller
high-signal specialist set covers AI, Robotics, Energy and Scientific research.
The live `validate-feeds --live` pass on 2026-11-30 reported all 22 enabled
sources `ok`, HTTP 200 with a usable feed document and zero failures.

## Verified endpoints

| ID | Name | URL | Categories | Lang | Type | Weight | HTTP | Entries |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `bbc_world` | BBC News — World | <https://feeds.bbci.co.uk/news/world/rss.xml> | international | en | journalism | 0.85 | 200 | 24 |
| `guardian_world` | The Guardian — World | <https://www.theguardian.com/world/rss> | international | en | journalism | 0.85 | 200 | 45 |
| `economist_international` | The Economist — International | <https://www.economist.com/international/rss.xml> | international, politics | en | journalism | 0.85 | 200 | 100 |
| `rtp_noticias` | RTP Notícias | <https://www.rtp.pt/noticias/rss> | portugal | pt | journalism | 0.80 | 200 | 50 |
| `publico` | Público | <https://feeds.feedburner.com/PublicoRSS> | portugal, politics | pt | journalism | 0.80 | 200 | 10 |
| `observador` | Observador | <https://observador.pt/feed/> | portugal, politics | pt | journalism | 0.75 | 200 | 51 |
| `cnn_portugal` | CNN Portugal | <https://cnnportugal.iol.pt/rss.xml> | portugal | pt | journalism | 0.80 | 200 | 50 |
| `eco_sapo` | ECO — Economia Online | <https://eco.sapo.pt/feed/> | portugal, politics | pt | journalism | 0.70 | 200 | 22 |
| `dinheiro_vivo` | Dinheiro Vivo | <https://www.dinheirovivo.pt/feed/> | portugal, politics | pt | journalism | 0.70 | 200 | 18 |
| `visao` | Visão | <https://visao.pt/feed/> | portugal, politics | pt | journalism | 0.75 | 200 | 10 |
| `politico_eu` | Politico Europe | <https://www.politico.eu/feed/> | politics | en | journalism | 0.80 | 200 | 10 |
| `mit_tech_review` | MIT Technology Review | <https://www.technologyreview.com/feed/> | ai, scientific | en | journalism | 0.80 | 200 | 10 |
| `ieee_spectrum_ai` | IEEE Spectrum — Artificial Intelligence | <https://spectrum.ieee.org/feeds/topic/artificial-intelligence.rss> | ai | en | journalism | 0.85 | 200 | 30 |
| `ieee_spectrum_robotics` | IEEE Spectrum — Robotics | <https://spectrum.ieee.org/feeds/topic/robotics.rss> | robotics | en | journalism | 0.85 | 200 | 30 |
| `therobotreport` | The Robot Report | <https://www.therobotreport.com/feed/> | robotics | en | journalism | 0.70 | 200 | 15 |
| `carbonbrief` | Carbon Brief | <https://www.carbonbrief.org/feed/> | energy, scientific | en | journalism | 0.80 | 200 | 12 |
| `science_org_news` | Science — News | <https://www.science.org/rss/news_current.xml> | scientific | en | journalism | 0.90 | 200 | 10 |
| `abola` | A Bola | <https://www.abola.pt/rss-articles.xml> | football | pt | journalism | 0.80 | 200 | 100 |
| `record` | Record | <https://www.record.pt/rss> | football | pt | journalism | 0.75 | 200 | 20 |
| `maisfutebol` | Maisfutebol | <https://maisfutebol.iol.pt/rss> | football | pt | journalism | 0.70 | 200 | 20 |
| `le_dessous_des_cartes` | Le Dessous des Cartes — ARTE (YouTube) | <https://www.youtube.com/feeds/videos.xml?channel_id=UCHGMBrXUzClgjEzBMei-Jdw> | video_picks | fr | journalism | 0.80 | 200 | 15 |
| `razao_automovel` | Razão Automóvel (YouTube) | <https://www.youtube.com/feeds/videos.xml?channel_id=UC8qGyNRvqLz0ebSljdsB4jw> | video_picks | pt | journalism | 0.70 | 200 | 15 |

`weight` is an editorial preference used as the `Q` component of the ranking
score. It is not a credibility rating and must not be described as one.

## Rejected candidates

These were probed during curation and deliberately left out. A source is not added
on the strength of a homepage or a guessed path.

| Publisher | Observed outcome | Decision |
| --- | --- | --- |
| Jornal de Notícias (JN) | `jn.pt/rss`, `rss.xml`, `feed.xml`, `feed/`, `sindicacao/rss` and `rss.aspx` produced no usable feed | excluded; no working RSS found |
| `o JOGO` | `/feed/`, `/rss`, `/rss.xml`, topic feeds and sitemap produced no usable feed | excluded; no scraper added |
| ESA (European Space Agency) | every candidate endpoint returned `404` | no usable feed found; excluded |
| Expresso | `403 Forbidden` | blocked to automated clients; excluded |
| Diário de Notícias (DN) | `404` on candidate endpoints | excluded |
| Público (direct site feed) | `404`; the FeedBurner mirror works and is the endpoint shipped above | direct endpoint excluded |
| IEA | `404` | excluded |
| IMF | `404` | excluded |
| EurekAlert | `404` | excluded |
| Recharge | `403` | excluded |
| OECD | `404` | excluded |
| airborne-wind-europe.eu | DNS resolution failure | excluded |
| Nature (all endpoints) | HTML challenge document, not a feed | excluded; replaced by `science_org_news` |
| IEEE Spectrum — Automation (`feeds/topic/automation.rss`) | `404` | excluded |

Long-tail feeds that were previously enabled (additional world outlets, vendor
blogs, multiple arXiv feeds, aggregators and the five Space sources) were also
removed in the 2026-11-30 curation. They are not re-added without a live
verification and an explicit owner decision.

No candidate was added with a substituted URL or an inferred path. If a
publisher later publishes a working endpoint, verify it live first and record the
new `http_status`, `entry_count` and `checked_at` in `config/feeds.yaml`.

## Known endpoint quirks

These are behaviours the collector already handles; they are recorded so a future
change does not silently break a source.

- **RSS 1.0 / RDF** (`science_org_news`): `feedparser` exposes `dc:date` as the
  updated timestamp. The normaliser falls back to it when no publication date is
  present, so the article still gets a stable date.
- **FeedBurner** (`publico`): the publisher's own feed 404s, so the mirror is the
  canonical endpoint for this source.
- **YouTube Atom** (`le_dessous_des_cartes`, `razao_automovel`): official channel
  feeds; the collector treats them as ordinary sources and the digest links to
  the video page without embedding a player.
- **A Bola**: returns a large article list; the per-feed entry cap bounds the
  work. Do not raise the cap casually.

## YouTube feeds

The two requested channels are integrated through YouTube's official Atom feed:

| Channel | Source id | Feed URL | Category | Language | Weight |
| --- | --- | --- | --- | --- | --- |
| Le Dessous des Cartes — ARTE | `le_dessous_des_cartes` | <https://www.youtube.com/feeds/videos.xml?channel_id=UCHGMBrXUzClgjEzBMei-Jdw> | video_picks | fr | 0.80 |
| Razão Automóvel | `razao_automovel` | <https://www.youtube.com/feeds/videos.xml?channel_id=UC8qGyNRvqLz0ebSljdsB4jw> | video_picks | pt | 0.70 |

Video entries are treated as ordinary sources: titles, descriptions and publication
dates come from the Atom feed. The `video_picks` category is `source_only`, so it
accepts only those two channels and keeps just the latest video of each; the digest
renders it at the end as a card with a compact fifty-word summary, a clickable
YouTube link and an `hqdefault` thumbnail.

## Re-verifying

Offline (no network), checks URL shape and prints the recorded verification
metadata:

```bash
docker run --rm -v "$PWD:/app" -v "$PWD/.tmpdata:/data" \
  -e DI_DATABASE_PATH=/data/news.sqlite3 daily-intelligence-dev \
  python -m daily_intelligence validate-feeds
```

Live, requests every enabled feed. This is a manual operation, never part of the
test suite or CI:

```bash
docker run --rm -v "$PWD:/app" -v "$PWD/.tmpdata:/data" \
  -e DI_DATABASE_PATH=/data/news.sqlite3 daily-intelligence-dev \
  python -m daily_intelligence validate-feeds --live
```

Exit code `0` means every enabled source answered with a usable document; `1`
means at least one failed or an invalid URL is configured. A live failure is a
signal to investigate, not to delete the source automatically.
