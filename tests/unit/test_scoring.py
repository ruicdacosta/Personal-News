"""Score components, weighting and rejection of invalid input."""

from __future__ import annotations

import hashlib
import math
from datetime import UTC, datetime, timedelta

import pytest

from daily_intelligence.configuration import (
    CategoryConfig,
    InterestRule,
    ScoreWeights,
)
from daily_intelligence.processing.classification import CategoryClassification
from daily_intelligence.processing.records import ArticleRecord
from daily_intelligence.processing.scoring import (
    compute_score,
    freshness,
    interest,
    novelty,
)
from daily_intelligence.processing.text import normalize_title, title_hash

NOW = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)


def _article(**overrides: object) -> ArticleRecord:
    title = str(overrides.get("title", "A robotics story"))
    canonical = str(overrides.get("canonical_url", "https://example.com/a"))
    values: dict[str, object] = {
        "id": "article-1",
        "title": title,
        "normalized_title": normalize_title(title),
        "title_hash": title_hash(normalize_title(title)),
        "canonical_url": canonical,
        "canonical_url_hash": hashlib.sha256(canonical.encode()).hexdigest(),
        "description_text": None,
        "published_at": NOW - timedelta(hours=1),
        "first_seen_at": NOW,
        "language": "en",
        "is_preprint": False,
        "source_id": "source-1",
        "source_name": "Source",
        "source_weight": 0.8,
        "source_categories": ("robotics",),
    }
    values.update(overrides)
    return ArticleRecord(**values)  # type: ignore[arg-type]


def _category(**overrides: object) -> CategoryConfig:
    values: dict[str, object] = {
        "id": "robotics",
        "name": "Robotics",
        "order": 4,
        "source_prior": 0.72,
        "half_life_hours": 24,
        "max_age_hours": 168,
    }
    values.update(overrides)
    return CategoryConfig.model_validate(values)


def _classification(relevance: float = 0.6) -> CategoryClassification:
    return CategoryClassification(
        article_id="article-1",
        category_id="robotics",
        relevance=relevance,
        decision="accepted",
        reason=None,
        matched_terms=("robotics",),
        negative_terms=(),
    )


def test_freshness_halves_every_half_life() -> None:
    assert freshness(NOW, NOW, 24) == pytest.approx(1.0)
    assert freshness(NOW - timedelta(hours=24), NOW, 24) == pytest.approx(0.5)
    assert freshness(NOW - timedelta(hours=48), NOW, 24) == pytest.approx(0.25)
    assert freshness(NOW + timedelta(hours=5), NOW, 24) == pytest.approx(1.0)


def test_freshness_rejects_non_finite_half_life() -> None:
    with pytest.raises(ValueError):
        freshness(NOW, NOW, math.nan)


def test_interest_uses_the_highest_matching_rule() -> None:
    rules = (
        InterestRule(phrase="robotics", weight=0.9),
        InterestRule(phrase="sensor fusion", weight=0.95, categories=("robotics",)),
        InterestRule(phrase="robotics", weight=0.4),
    )
    value, phrases = interest(_article(title="Robotics and sensor fusion"), "robotics", rules)
    assert value == pytest.approx(0.95)
    assert phrases == ("sensor fusion",)


def test_interest_respects_category_restrictions() -> None:
    rules = (InterestRule(phrase="robotics", weight=0.9, categories=("energy",)),)
    value, phrases = interest(_article(title="Robotics"), "robotics", rules)
    assert value == 0.0
    assert phrases == ()


def test_interest_is_accent_insensitive() -> None:
    rules = (InterestRule(phrase="robótica", weight=0.8),)
    value, _ = interest(_article(title="Robotica avancada"), "robotics", rules)
    assert value == pytest.approx(0.8)


def test_novelty_distinguishes_new_seen_and_suppressed() -> None:
    new_value, new_reason = novelty(_article(), in_history=False, reference=NOW)
    old_value, old_reason = novelty(
        _article(first_seen_at=NOW - timedelta(hours=3)),
        in_history=False,
        reference=NOW,
    )
    history_value, history_reason = novelty(_article(), in_history=True, reference=NOW)
    assert (new_value, new_reason) == (1.0, "novelty:new")
    assert (old_value, old_reason) == (0.5, "novelty:seen_before")
    assert (history_value, history_reason) == (0.0, "novelty:suppressed_history")


def test_score_uses_normalised_weights() -> None:
    article = _article()
    category = _category(half_life_hours=24)
    score = compute_score(
        article,
        category,
        _classification(0.8),
        weights=ScoreWeights(),
        interest_rules=(InterestRule(phrase="robotics", weight=0.5),),
        now=NOW,
        reference=NOW,
        in_history=False,
    )
    expected = 100 * (
        0.35 * 0.8
        + 0.25 * freshness(article.published_at, NOW, 24)
        + 0.15 * 0.8
        + 0.15 * 0.5
        + 0.10 * 1.0
    )
    assert score.score == pytest.approx(expected)
    assert score.components["relevance"] == pytest.approx(0.8)
    assert score.components["source_quality"] == pytest.approx(0.8)
    assert any(reason.startswith("interest:robotics") for reason in score.reasons)


def test_custom_weights_are_normalised() -> None:
    score = compute_score(
        _article(),
        _category(),
        _classification(1.0),
        weights=ScoreWeights(
            relevance=2.0,
            freshness=1.0,
            source_quality=1.0,
            interest=0.0,
            novelty=0.0,
        ),
        interest_rules=(),
        now=NOW,
        reference=NOW,
        in_history=False,
    )
    assert score.components["interest"] == 0.0
    assert score.components["novelty"] == 1.0
    assert score.score <= 100.0


def test_rejected_classification_cannot_be_scored() -> None:
    rejected = CategoryClassification(
        article_id="article-1",
        category_id="robotics",
        relevance=0.1,
        decision="rejected",
        reason="relevance_below_threshold",
        matched_terms=(),
        negative_terms=(),
    )
    with pytest.raises(ValueError, match="rejected"):
        compute_score(
            _article(),
            _category(),
            rejected,
            weights=ScoreWeights(),
            interest_rules=(),
            now=NOW,
            reference=NOW,
            in_history=False,
        )
