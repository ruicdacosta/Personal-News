# Ranking algorithm

This document describes the deterministic processing pipeline that turns stored
articles into a ranked, de-duplicated list of stories. The contract is
`docs/IMPLEMENTATION_SPEC.md` §7; configuration lives in `config/categories.yaml`,
`config/ranking.yaml` and `config/interests.yaml`.

There is no LLM, no remote service and no randomness. Given the same database,
configuration and clock, the output is byte-for-byte reproducible.

## Pipeline order

```
articles ──> classification ──> scoring ──> clustering ──> selection
             (per category)     (per accepted pair)  (stories)   (per edition)
```

1. **Classification** decides which categories an article is eligible for and
   records why.
2. **Scoring** computes `R`, `F`, `Q`, `P`, `D` for every accepted
   `(article, category)` pair.
3. **Clustering** merges articles that describe the same story.
4. **Selection** chooses at most one category per story and fills the edition
   within the caps.

Classification and scoring happen before clustering so the cluster
representative can be chosen by score. Clustering never depends on scores.

## Inputs

Processing reads articles whose `first_seen_at` is inside the largest enabled
category age limit (or the dedupe window, whichever is longer), capped at
`ranking.dedupe.max_candidates`. When an article has several source occurrences,
the highest-weight source wins (ties by source id). This keeps `Q` and the
category prior independent of insertion order.

History suppression reads `story_history` for editions on or after
`today - ranking.history.suppression_days`.

## Classification

For one article and one category:

```
prior          = category.source_prior if category is associated with the source else 0
keyword_score  = min(1, weighted_hits / 2.5)
weighted_hits  = sum over positive phrases of
                 min(title_hits, 3) * 1.0 + min(description_hits, 3) * 0.5
relevance      = clamp(0.55 * prior + 0.45 * keyword_score)
```

- Matching is case- and accent-insensitive, on word boundaries, over the
  original title and plain-text description.
- A phrase counts once for the `matched_terms` explanation even when it occurs
  several times; only the numeric score uses the capped count.
- **Exclusions** (`interests.exclusions`) reject the article for every category
  before anything else.
- **Negative keywords** reject a category when more than
  `ranking.thresholds.max_negative_matches` distinct negative phrases match.
- A category is rejected when `relevance < ranking.thresholds.min_relevance`.

Decisions are stored in `article_categories` with the positive and negative
terms as JSON, so `explain-score` can show the evidence.

## Scoring

```
score = 100 * (w_R*R + w_F*F + w_Q*Q + w_P*P + w_D*D)
```

Weights are normalised to sum to 1, so a custom weighting cannot exceed 100.
Every component is clamped to `[0, 1]`; a non-finite component raises instead of
being stored.

| Component | Definition |
| --- | --- |
| `R` relevance | classification relevance |
| `F` freshness | `2 ** (-age_hours / category.half_life_hours)`, age floored at 0 |
| `Q` source quality | the source's configured `weight` (editorial preference, **not** credibility) |
| `P` interest | highest matching `interests` rule weight for the category (rules with a `categories` list only apply there) |
| `D` novelty | `1.0` if first seen in the current collection cycle, `0.5` if seen earlier, `0.0` if already in edition history |

The novelty reference is the `started_at` of the most recent collection run. If
no run exists, the reference is 24 hours before processing time.

Component values and human-readable reasons are stored in `article_scores`
(`components_json`, `reasons_json`).

## Deduplication and clustering

Articles are ordered by `(first_seen_at, id)`. A greedy pass compares each
article with every existing cluster's representative and up to three of its
earliest members. The first similarity that passes its threshold wins:

| Step | Test | Similarity recorded |
| --- | --- | --- |
| 1 | same canonical URL hash | `1.0`, `canonical_url` |
| 2 | same normalised title hash | `1.0`, `exact_title` |
| 3 | RapidFuzz `token_set_ratio` ≥ `fuzzy_title_threshold` (92) | ratio / 100, `fuzzy_title` |
| 4 | TF-IDF cosine ≥ `cosine_threshold` (0.85) | cosine, `tfidf_cosine` |

TF-IDF is pure Python: accent-folded tokens, document frequency over the current
candidate window, L2-normalised vectors, title and description weighted by
`ranking.dedupe.title_weight` / `description_weight`.

The bounded member comparison is deliberate: comparing only the representative
would miss paraphrases, while comparing every pair would allow transitive
chaining (A≈B, B≈C ⇒ A≈C). Three key members keep merging useful without
collapsing unrelated stories.

A cluster id is the first 16 hex characters of `sha256` over the sorted member
ids. The representative is the member with the highest best-category score,
then the earliest `first_seen_at`, then the lowest id. Evidence (matched member,
similarity, method) is stored in `story_clusters.evidence_json` and
`cluster_members`.

**Known limitation:** cross-language duplication (for example an English and a
Portuguese report of the same event) is not detected reliably by title
similarity. This is documented rather than hidden.

## Selection

Each cluster contributes one candidate per category accepted for its
representative. Candidates are filtered by:

- cluster suppressed by edition history;
- article age above `category.max_age_hours`;
- score below `category.min_score` (or the global minimum).

Eligible candidates are sorted by:

1. score, descending;
2. publication time, newest first;
3. source weight, highest first;
4. category order;
5. article id.

Then a greedy pass selects:

- at most one story per cluster (one appearance per edition);
- at most `category.max_articles` or `publication.max_articles_per_category` per
  category;
- at most `category.max_per_source` or
  `ranking.selection.max_per_source_per_category` per source per category;
- at most `publication.max_daily_articles` per edition.

Caps are ceilings, never quotas: a category with fewer qualifying stories is
simply shorter and may be omitted from the digest. If
`ranking.selection.allow_diversity_fallback` is true, a second pass may add
another story from the same source when the category still has room; the story
is marked `diversity_fallback` so the exception is auditable.

Stories are ranked per category by the same sort key. Category order comes from
`categories.yaml`, so the edition layout is stable.

## Inspecting a decision

```bash
python -m daily_intelligence list-articles --json
python -m daily_intelligence explain-score <article-id>
python -m daily_intelligence explain-score <article-id> --json
```

`explain-score` prints the stored classification decisions, matched terms, score
components and reasons. It never recomputes with a different clock or
configuration, so it shows what the last processing run actually decided.

## Determinism checklist

- No wall-clock reads outside the injected clock.
- No randomness.
- No network access during processing.
- Stable ordering at every step; no reliance on SQLite row order or dict
  insertion order.
- TF-IDF vocabulary and weights are derived from a fixed, ordered candidate set.
- Cluster ids derive from member ids, not from creation time.
