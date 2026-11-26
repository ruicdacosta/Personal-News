"""Deterministic scoring.

``score = 100 * sum(weight_i * component_i)`` with normalised weights. Every
component is clamped to ``[0, 1]`` and non-finite values are rejected rather
than silently propagated. Component values and human-readable reasons are kept
so they can be persisted and inspected.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from daily_intelligence.configuration import (
    CategoryConfig,
    InterestRule,
    ScoreWeights,
)
from daily_intelligence.processing.classification import CategoryClassification
from daily_intelligence.processing.records import ArticleRecord
from daily_intelligence.processing.text import count_phrase, fold_for_matching


@dataclass(frozen=True)
class ArticleScore:
    article_id: str
    category_id: str
    components: dict[str, float]
    score: float
    reasons: tuple[str, ...]


def _clamp(value: float) -> float:
    if not math.isfinite(value):
        raise ValueError(f"non-finite score component: {value!r}")
    return max(0.0, min(1.0, value))


def freshness(published_at: datetime, now: datetime, half_life_hours: float) -> float:
    """Exponential decay with the configured half-life."""
    age_hours = max(0.0, (now - published_at).total_seconds() / 3600.0)
    return _clamp(2.0 ** (-age_hours / half_life_hours))


def interest(
    article: ArticleRecord,
    category_id: str,
    rules: tuple[InterestRule, ...],
) -> tuple[float, tuple[str, ...]]:
    """Highest matching interest weight for this category, with the phrase."""
    text = fold_for_matching(f"{article.title} {article.description_text or ''}")
    best = 0.0
    best_phrase: str | None = None
    for rule in rules:
        if rule.categories and category_id not in rule.categories:
            continue
        if count_phrase(text, rule.phrase) == 0:
            continue
        if rule.weight > best or (rule.weight == best and best_phrase is None):
            best = rule.weight
            best_phrase = rule.phrase
    if best_phrase is None:
        return 0.0, ()
    return _clamp(best), (best_phrase,)


def novelty(
    article: ArticleRecord,
    *,
    in_history: bool,
    reference: datetime,
) -> tuple[float, str]:
    """1.0 for stories first seen in the current cycle, 0.5 for older ones.

    A story already published inside the suppression window scores 0.0; the
    selector also filters it out, so the component documents why.
    """
    if in_history:
        return 0.0, "novelty:suppressed_history"
    if article.first_seen_at >= reference:
        return 1.0, "novelty:new"
    return 0.5, "novelty:seen_before"


def compute_score(
    article: ArticleRecord,
    category: CategoryConfig,
    classification: CategoryClassification,
    *,
    weights: ScoreWeights,
    interest_rules: tuple[InterestRule, ...],
    now: datetime,
    reference: datetime,
    in_history: bool,
) -> ArticleScore:
    if classification.decision != "accepted":
        raise ValueError("cannot score a rejected classification")

    relevance = _clamp(classification.relevance)
    fresh = freshness(article.published_at, now, category.half_life_hours)
    quality = _clamp(article.source_weight)
    personal, interest_phrases = interest(article, category.id, interest_rules)
    novel, novelty_reason = novelty(article, in_history=in_history, reference=reference)

    components = {
        "relevance": relevance,
        "freshness": fresh,
        "source_quality": quality,
        "interest": personal,
        "novelty": novel,
    }
    normalised = weights.normalised()
    score = 100.0 * sum(normalised[name] * components[name] for name in components)
    if not math.isfinite(score):
        raise ValueError("computed a non-finite score")
    score = max(0.0, min(100.0, score))

    reasons: list[str] = [
        f"relevance:{relevance:.4f}",
        f"freshness:{fresh:.4f} (half-life {category.half_life_hours:g}h)",
        f"source_quality:{quality:.4f}",
    ]
    if interest_phrases:
        reasons.append(f"interest:{interest_phrases[0]}={personal:.4f}")
    else:
        reasons.append("interest:none")
    reasons.append(novelty_reason)

    return ArticleScore(
        article_id=article.id,
        category_id=category.id,
        components=components,
        score=score,
        reasons=tuple(reasons),
    )
