"""Deterministic category classification.

Relevance combines two signals:

* a feed-category prior, taken from the source association and the category's
  configured ``source_prior``;
* weighted bilingual phrase matching over title and description, with word
  boundaries, accent folding and capped repeated matches.

Exclusions and negative keywords reject a category before ranking. A category
flagged ``source_only`` ignores keyword evidence entirely and only accepts
articles delivered by sources associated with that category. Every decision
carries the terms that produced it so ``explain-score`` can show why.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from daily_intelligence.configuration import CategoryConfig, Thresholds
from daily_intelligence.processing.records import ArticleRecord
from daily_intelligence.processing.text import count_phrase, fold_for_matching

Decision = Literal["accepted", "rejected"]

TITLE_MATCH_WEIGHT = 1.0
DESCRIPTION_MATCH_WEIGHT = 0.5
MAX_MATCHES_PER_PHRASE = 3
KEYWORD_SATURATION = 2.5
PRIOR_WEIGHT = 0.55
KEYWORD_WEIGHT = 0.45


@dataclass(frozen=True)
class CategoryClassification:
    article_id: str
    category_id: str
    relevance: float
    decision: Decision
    reason: str | None
    matched_terms: tuple[str, ...]
    negative_terms: tuple[str, ...]


def _clamp(value: float) -> float:
    return max(0.0, min(1.0, value))


def _matches(text: str, phrases: tuple[str, ...]) -> tuple[str, ...]:
    if not text:
        return ()
    hits: list[str] = []
    for phrase in phrases:
        if count_phrase(text, phrase) > 0 and phrase not in hits:
            hits.append(phrase)
    return tuple(hits)


def _keyword_score(title: str, description: str, phrases: tuple[str, ...]) -> float:
    weighted = 0.0
    for phrase in phrases:
        title_hits = min(count_phrase(title, phrase), MAX_MATCHES_PER_PHRASE)
        description_hits = min(count_phrase(description, phrase), MAX_MATCHES_PER_PHRASE)
        weighted += title_hits * TITLE_MATCH_WEIGHT
        weighted += description_hits * DESCRIPTION_MATCH_WEIGHT
    return _clamp(weighted / KEYWORD_SATURATION)


def classify_article(
    article: ArticleRecord,
    category: CategoryConfig,
    *,
    exclusions: tuple[str, ...],
    thresholds: Thresholds,
) -> CategoryClassification:
    """Classify one article for one category. Pure and deterministic."""
    title = fold_for_matching(article.title)
    description = fold_for_matching(article.description_text or "")

    excluded = _matches(f"{title} {description}", exclusions)
    if excluded:
        return CategoryClassification(
            article_id=article.id,
            category_id=category.id,
            relevance=0.0,
            decision="rejected",
            reason=f"excluded:{excluded[0]}",
            matched_terms=(),
            negative_terms=excluded,
        )

    negative = _matches(f"{title} {description}", category.keywords.negative)
    if len(negative) > thresholds.max_negative_matches:
        return CategoryClassification(
            article_id=article.id,
            category_id=category.id,
            relevance=0.0,
            decision="rejected",
            reason=f"negative_keywords:{len(negative)}",
            matched_terms=(),
            negative_terms=negative,
        )

    matched_title = _matches(title, category.keywords.positive)
    matched_description = _matches(description, category.keywords.positive)
    matched = tuple(dict.fromkeys((*matched_title, *matched_description)))

    prior = category.source_prior if category.id in article.source_categories else 0.0
    if category.source_only and category.id not in article.source_categories:
        return CategoryClassification(
            article_id=article.id,
            category_id=category.id,
            relevance=0.0,
            decision="rejected",
            reason="source_not_associated",
            matched_terms=(),
            negative_terms=(),
        )
    keyword = _keyword_score(title, description, category.keywords.positive)
    relevance = _clamp(PRIOR_WEIGHT * prior + KEYWORD_WEIGHT * keyword)

    if relevance < thresholds.min_relevance:
        return CategoryClassification(
            article_id=article.id,
            category_id=category.id,
            relevance=relevance,
            decision="rejected",
            reason=f"relevance_below_threshold:{relevance:.4f}",
            matched_terms=matched,
            negative_terms=negative,
        )

    return CategoryClassification(
        article_id=article.id,
        category_id=category.id,
        relevance=relevance,
        decision="accepted",
        reason=None,
        matched_terms=matched,
        negative_terms=negative,
    )
