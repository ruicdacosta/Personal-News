# Roadmap

## 0.1.0 — MVP (in progress)

Deterministic collection, ranking and one daily Discord edition. See
`docs/IMPLEMENTATION_SPEC.md`.

## After 0.1.0

Ordered by expected value, not committed to a release.

1. **Local translation** — optional Argos Translate provider, cached by content
   hash, originals always retained and machine output labelled.
2. **Operational visibility** — export stats as JSON/CSV, richer health output,
   optional second notification destination for failures only.
3. **LAN-only dashboard** — read-only edition and source views first; any write
   path needs authentication, CSRF protection and no public exposure.
4. **Research depth** — DOI/Crossref enrichment, preprint versus peer-reviewed
   distinction, arXiv topic subscriptions.
5. **Weekly and monthly editions** — reuse the edition model with a different
   window and layout.
6. **Multi-channel routing** — per-category destinations, forum threads.
7. **Optional local LLM summaries** — grounded strictly in stored feed text, never
   required for the pipeline to run.

Explicitly not planned: cloud services, paid APIs, tracking, telemetry, or
anything that requires an inbound port by default.
