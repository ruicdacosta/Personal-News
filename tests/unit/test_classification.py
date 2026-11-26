"""Category classification: priors, phrase matching and rejections."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

import pytest

from daily_intelligence.configuration import CategoryConfig, Thresholds
from daily_intelligence.processing.classification import classify_article
from daily_intelligence.processing.records import ArticleRecord
from daily_intelligence.processing.text import normalize_title, title_hash

NOW = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)


def _article(**overrides: object) -> ArticleRecord:
    title = str(overrides.get("title", "A story about robotics"))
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
        "keywords": {
            "positive": ["robotics", "drone", "sensor fusion", "robótica"],
            "negative": ["toy review", "lottery"],
        },
    }
    values.update(overrides)
    return CategoryConfig.model_validate(values)


THRESHOLDS = Thresholds(min_relevance=0.25, max_negative_matches=1)


def test_associated_source_is_accepted_without_keyword_hits() -> None:
    result = classify_article(
        _article(title="Quarterly results"),
        _category(),
        exclusions=(),
        thresholds=THRESHOLDS,
    )
    assert result.decision == "accepted"
    assert result.relevance == 0.55 * 0.72
    assert result.matched_terms == ()


def test_unassociated_source_without_keywords_is_rejected() -> None:
    result = classify_article(
        _article(title="Quarterly results"),
        _category(id="space", name="Space", source_prior=0.72),
        exclusions=(),
        thresholds=THRESHOLDS,
    )
    assert result.decision == "rejected"
    assert result.reason is not None and result.reason.startswith("relevance_below_threshold")


def test_keyword_match_can_qualify_an_unassociated_source() -> None:
    result = classify_article(
        _article(title="A new drone for sensor fusion"),
        _category(id="space", name="Space", source_prior=0.72),
        exclusions=(),
        thresholds=THRESHOLDS,
    )
    assert result.decision == "accepted"
    assert "drone" in result.matched_terms
    assert "sensor fusion" in result.matched_terms


def test_title_matches_weigh_more_than_description_matches() -> None:
    title_match = classify_article(
        _article(title="drone", description_text=None),
        _category(id="space", name="Space", source_prior=0.0),
        exclusions=(),
        thresholds=Thresholds(min_relevance=0.0),
    )
    description_match = classify_article(
        _article(title="something else", description_text="drone"),
        _category(id="space", name="Space", source_prior=0.0),
        exclusions=(),
        thresholds=Thresholds(min_relevance=0.0),
    )
    assert title_match.relevance > description_match.relevance


def test_accent_folding_matches_portuguese_phrases() -> None:
    result = classify_article(
        _article(title="Novidades em robótica"),
        _category(id="space", name="Space", source_prior=0.0),
        exclusions=(),
        thresholds=THRESHOLDS,
    )
    assert "robótica" in result.matched_terms


def test_repeated_matches_are_capped() -> None:
    once = classify_article(
        _article(title="drone"),
        _category(id="space", name="Space", source_prior=0.0),
        exclusions=(),
        thresholds=Thresholds(min_relevance=0.0),
    )
    many = classify_article(
        _article(title="drone drone drone drone drone"),
        _category(id="space", name="Space", source_prior=0.0),
        exclusions=(),
        thresholds=Thresholds(min_relevance=0.0),
    )
    assert many.relevance == pytest.approx(0.45)
    assert once.relevance == pytest.approx(0.18)
    assert once.relevance < many.relevance


def test_negative_keywords_reject_a_category() -> None:
    result = classify_article(
        _article(title="drone toy review and lottery"),
        _category(),
        exclusions=(),
        thresholds=THRESHOLDS,
    )
    assert result.decision == "rejected"
    assert result.reason == "negative_keywords:2"
    assert set(result.negative_terms) == {"toy review", "lottery"}


def test_one_negative_keyword_is_tolerated_by_default() -> None:
    result = classify_article(
        _article(title="drone toy review"),
        _category(),
        exclusions=(),
        thresholds=THRESHOLDS,
    )
    assert result.decision == "accepted"


def test_exclusions_reject_every_category() -> None:
    result = classify_article(
        _article(title="A lottery result story"),
        _category(),
        exclusions=("lottery result",),
        thresholds=THRESHOLDS,
    )
    assert result.decision == "rejected"
    assert result.reason == "excluded:lottery result"
    assert result.negative_terms == ("lottery result",)
