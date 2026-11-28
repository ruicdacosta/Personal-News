# RSS/Atom source inventory

This document records the feed endpoints shipped in `config/feeds.yaml`, how they
were verified, and which candidates were rejected. It is evidence, not a
guarantee: publishers change, move and retire feeds without notice.

- Verification date: **2026-11-28**
- User-Agent used for every probe:
  `DailyIntelligence/0.1 (+https://github.com/ruicdacosta/Personal-News)`
- Enabled sources: **44**
- Method: one `GET` per candidate with redirects followed, a 20 s timeout and an
  8 MB cap. A candidate counted as usable only when the response body was an
  actual RSS, Atom or RDF document (root element `<rss>`, `<feed>` or
  `<rdf:RDF>`), not merely HTTP 200. The entry count is a snapshot from that
  moment.

Entry counts are stored next to each source in `config/feeds.yaml`
(`verification.entry_count`) and are refreshed by `validate-feeds --live` when an
operator runs it deliberately. They are not used by ranking or selection.

A second live pass ran on **2026-11-28** after fixing the two redirected sources
below; every enabled source answered with HTTP 200 and a usable document, and the
two newly added YouTube channel feeds were verified at the same time. A third
live pass on **2026-11-28** after the Portuguese/robotics source changes and the
`nature` replacement also reported all enabled sources `ok`. All sources reported
in the table below are the endpoints currently shipped in `config/feeds.yaml`.

## Verified endpoints

| ID | Name | URL | Categories | Lang | Type | Weight | HTTP | Entries |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `bbc_world` | BBC News — World | <https://feeds.bbci.co.uk/news/world/rss.xml> | international, politics | en | journalism | 0.85 | 200 | 32 |
| `guardian_world` | The Guardian — World | <https://www.theguardian.com/world/rss> | international, politics | en | journalism | 0.85 | 200 | 45 |
| `aljazeera_all` | Al Jazeera — All News | <https://www.aljazeera.com/xml/rss/all.xml> | international, politics | en | journalism | 0.75 | 200 | 25 |
| `dw_world` | Deutsche Welle — World | <https://rss.dw.com/rdf/rss-en-world> | international, politics | en | journalism | 0.80 | 200 | 12 |
| `france24_en` | France 24 — English | <https://www.france24.com/en/rss> | international, politics | en | journalism | 0.75 | 200 | 24 |
| `euronews_news` | Euronews — News | <https://www.euronews.com/rss?level=theme&name=news> | international, politics | en | journalism | 0.70 | 200 | 50 |
| `rtp_noticias` | RTP Notícias | <https://www.rtp.pt/noticias/rss> | portugal | pt | journalism | 0.80 | 200 | 50 |
| `publico` | Público | <https://feeds.feedburner.com/PublicoRSS> | portugal | pt | journalism | 0.80 | 200 | 10 |
| `observador` | Observador | <https://observador.pt/feed/> | portugal | pt | journalism | 0.75 | 200 | 51 |
| `cnn_portugal` | CNN Portugal | <https://cnnportugal.iol.pt/rss.xml> | portugal | pt | journalism | 0.80 | 200 | 50 |
| `eco_sapo` | ECO — Economia Online | <https://eco.sapo.pt/feed/> | portugal, politics | pt | journalism | 0.70 | 200 | 22 |
| `politico_eu` | Politico Europe | <https://www.politico.eu/feed/> | politics | en | journalism | 0.80 | 200 | 10 |
| `euractiv` | Euractiv | <https://www.euractiv.com/feed/> | politics | en | journalism | 0.70 | 200 | 100 |
| `ecb_press` | European Central Bank — Press | <https://www.ecb.europa.eu/rss/press.html> | politics | en | institution | 0.90 | 200 | 15 |
| `dinheiro_vivo` | Dinheiro Vivo | <https://www.dinheirovivo.pt/feed/> | portugal, politics | pt | journalism | 0.70 | 200 | 26 |
| `mit_tech_review` | MIT Technology Review | <https://www.technologyreview.com/feed/> | ai, scientific | en | journalism | 0.80 | 200 | 10 |
| `ieee_spectrum_ai` | IEEE Spectrum — Artificial Intelligence | <https://spectrum.ieee.org/feeds/topic/artificial-intelligence.rss> | ai | en | journalism | 0.85 | 200 | 30 |
| `techcrunch_ai` | TechCrunch — Artificial Intelligence | <https://techcrunch.com/category/artificial-intelligence/feed/> | ai | en | journalism | 0.65 | 200 | 20 |
| `deepmind_blog` | Google DeepMind — Blog | <https://deepmind.google/blog/rss.xml> | ai | en | vendor | 0.80 | 200 | 100 |
| `openai_news` | OpenAI — News | <https://openai.com/news/rss.xml> | ai | en | vendor | 0.80 | 200 | 1430 |
| `arxiv_cs_cv` | arXiv — Computer Vision (cs.CV) | <https://export.arxiv.org/rss/cs.CV> | ai | en | research | 0.80 | 200 | 0 |
| `ieee_spectrum_robotics` | IEEE Spectrum — Robotics | <https://spectrum.ieee.org/feeds/topic/robotics.rss> | robotics | en | journalism | 0.85 | 200 | 30 |
| `therobotreport` | The Robot Report | <https://www.therobotreport.com/feed/> | robotics | en | journalism | 0.70 | 200 | 15 |
| `techcrunch_robotics` | TechCrunch — Robotics | <https://techcrunch.com/category/robotics/feed/> | robotics | en | journalism | 0.70 | 200 | 20 |
| `robotics_automation_news` | Robotics & Automation News | <https://roboticsandautomationnews.com/feed/> | robotics | en | journalism | 0.65 | 200 | 15 |
| `robohub` | Robohub | <https://robohub.org/feed/> | robotics | en | blog | 0.70 | 200 | 75 |
| `ros_discourse` | ROS Discourse | <https://discourse.ros.org/latest.rss> | robotics | en | aggregator | 0.55 | 200 | 30 |
| `arxiv_cs_ro` | arXiv — Robotics (cs.RO) | <https://export.arxiv.org/rss/cs.RO> | robotics | en | research | 0.85 | 200 | 158 |
| `pv_magazine` | pv magazine | <https://www.pv-magazine.com/feed/> | energy | en | journalism | 0.75 | 200 | 10 |
| `windpowermonthly` | Windpower Monthly | <https://www.windpowermonthly.com/rss/news> | energy | en | journalism | 0.70 | 200 | 20 |
| `carbonbrief` | Carbon Brief | <https://www.carbonbrief.org/feed/> | energy, scientific | en | journalism | 0.80 | 200 | 12 |
| `cleantechnica` | CleanTechnica | <https://cleantechnica.com/feed/> | energy | en | blog | 0.60 | 200 | 45 |
| `arxiv_eess_sy` | arXiv — Systems and Control (eess.SY) | <https://export.arxiv.org/rss/eess.SY> | energy, robotics | en | research | 0.80 | 200 | 0 |
| `science_org_news` | Science — News | <https://www.science.org/rss/news_current.xml> | scientific | en | journalism | 0.90 | 200 | 10 |
| `phys_org` | Phys.org | <https://phys.org/rss-feed/> | scientific | en | aggregator | 0.70 | 200 | 30 |
| `sciencedaily` | ScienceDaily | <https://www.sciencedaily.com/rss/all.xml> | scientific | en | aggregator | 0.65 | 200 | 60 |
| `bbc_science` | BBC News — Science and Environment | <https://www.bbc.co.uk/news/science_and_environment/rss.xml> | scientific | en | journalism | 0.75 | 200 | 42 |
| `nasa_breaking` | NASA — Breaking News | <https://www.nasa.gov/rss/dyn/breaking_news.rss> | space | en | institution | 0.90 | 200 | 10 |
| `spacenews` | SpaceNews | <https://spacenews.com/feed/> | space | en | journalism | 0.80 | 200 | 12 |
| `space_com` | Space.com | <https://www.space.com/feeds.xml> | space | en | journalism | 0.65 | 200 | 50 |
| `nasaspaceflight` | NASASpaceflight | <https://www.nasaspaceflight.com/feed/> | space | en | journalism | 0.70 | 200 | 10 |
| `ieee_spectrum_aerospace` | IEEE Spectrum — Aerospace | <https://spectrum.ieee.org/feeds/topic/aerospace.rss> | space | en | journalism | 0.80 | 200 | 30 |
| `le_dessous_des_cartes` | Le Dessous des Cartes — ARTE (YouTube) | <https://www.youtube.com/feeds/videos.xml?channel_id=UCHGMBrXUzClgjEzBMei-Jdw> | video_picks | fr | journalism | 0.80 | 200 | 15 |
| `razao_automovel` | Razão Automóvel (YouTube) | <https://www.youtube.com/feeds/videos.xml?channel_id=UC8qGyNRvqLz0ebSljdsB4jw> | video_picks | pt | journalism | 0.70 | 200 | 15 |

`weight` is an editorial preference used as the `Q` component of the ranking
score. It is not a credibility rating and must not be described as one.

## Rejected candidates

These were probed during the same session and deliberately left out. A source is
not added on the strength of a homepage or a guessed path.

| Publisher | Observed outcome | Decision |
| --- | --- | --- |
| ESA (European Space Agency) | every candidate endpoint returned `404` | no usable feed found; excluded |
| Expresso | `403 Forbidden` | blocked to automated clients; excluded |
| Diário de Notícias (DN) | `404` on candidate endpoints | excluded |
| Jornal de Notícias (JN) | `404` on candidate endpoints | excluded |
| Público (direct site feed) | `404`; the FeedBurner mirror works and is the endpoint shipped above | direct endpoint excluded |
| IEA | `404` | excluded |
| IMF | `404` | excluded |
| EurekAlert | `404` | excluded |
| Recharge | `403` | excluded |
| OECD | `404` | excluded |
| airborne-wind-europe.eu | DNS resolution failure | excluded |
| Nature (all endpoints) | HTML challenge document, not a feed | excluded; replaced by `science_org_news` |
| IEEE Spectrum — Automation (`feeds/topic/automation.rss`) | `404` | excluded |

No candidate was added with a substituted URL or an inferred path. If a
publisher later publishes a working endpoint, verify it live first and record the
new `http_status`, `entry_count` and `checked_at` in `config/feeds.yaml`.

## Known endpoint quirks

These are behaviours the collector already handles; they are recorded so a future
change does not silently break a source.

- **RSS 1.0 / RDF** (`dw_world`, `science_org_news`): `feedparser` exposes
  `dc:date` as the updated timestamp. The normaliser falls back to it when no
  publication date is present, so the article still gets a stable date.
- **Nature removed**: every Nature endpoint now serves a 3 KB HTML challenge
  document (CSP + `DOCTYPE html`) to the container, which the safe XML parser
  rejects. Replaced by `science_org_news`, a verified RDF feed.
- **arXiv** (`arxiv_cs_cv`, `arxiv_cs_ro`, `arxiv_eess_sy`): valid feeds. `cs.CV`
  and `eess.SY` legitimately had zero entries at probe time; an empty feed is not
  an error. `cs.RO` is the highest-volume arXiv source.
- **OpenAI News**: returns roughly 1 400 entries. The per-feed entry cap and the
  global cycle deadline bound the work; do not raise the cap casually.
- **DeepMind Blog**: serves gzip without waiting for `Accept-Encoding`
  negotiation. `httpx` decompresses transparently and the size cap is applied
  after decompression.
- **Space.com**: response is close to 1 MB, the largest verified payload. It is
  under the default `max_response_bytes`; lowering that limit below 1 MB would
  drop this source.
- **FeedBurner** (`publico`): the publisher's own feed 404s, so the mirror is the
  canonical endpoint for this source.
- **Windpower Monthly** (`windpowermonthly`): the previously configured
  `https://www.windpowermonthly.com/rss` endpoint answered with an HTTP 301 to
  `http://www.windpowermonthly.com/rss/news`, and the collector refuses plain HTTP
  redirects. The shipped endpoint is now `https://www.windpowermonthly.com/rss/news`.
- **Space.com** (`space_com`): the previously configured `https://www.space.com/feeds/all`
  endpoint answered with an HTTP 301 to `https://www.space.com/feeds.xml`, including
  the plain-HTTP hop. The shipped endpoint is now `https://www.space.com/feeds.xml`.

## YouTube feeds

The two requested channels are integrated through YouTube's official Atom feed:

| Channel | Source id | Feed URL | Category | Language | Weight |
| --- | --- | --- | --- | --- | --- |
| Le Dessous des Cartes — ARTE | `le_dessous_des_cartes` | <https://www.youtube.com/feeds/videos.xml?channel_id=UCHGMBrXUzClgjEzBMei-Jdw> | video_picks | fr | 0.80 |
| Razão Automóvel | `razao_automovel` | <https://www.youtube.com/feeds/videos.xml?channel_id=UC8qGyNRvqLz0ebSljdsB4jw> | video_picks | pt | 0.70 |

Video entries are treated as ordinary sources: titles, descriptions and publication
dates come from the Atom feed. The `video_picks` category is `source_only`, so it
accepts only those two channels and keeps just the latest video of each; the digest
renders it at the end as a card with a compact thirty-word summary, a clickable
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
