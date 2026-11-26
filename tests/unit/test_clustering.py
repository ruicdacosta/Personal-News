"""Greedy clustering: escalation, determinism and the recent window."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

from daily_intelligence.configuration import DedupeConfig
from daily_intelligence.processing.clustering import (
    cluster_articles,
    with_representative,
)
from daily_intelligence.processing.records import ArticleRecord
from daily_intelligence.processing.text import normalize_title, title_hash

NOW = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)


def _article(
    article_id: str,
    title: str,
    *,
    description: str | None = None,
    url: str | None = None,
    first_seen_at: datetime | None = None,
) -> ArticleRecord:
    canonical = url or f"https://example.com/{article_id}"
    return ArticleRecord(
        id=article_id,
        title=title,
        normalized_title=normalize_title(title),
        title_hash=title_hash(normalize_title(title)),
        canonical_url=canonical,
        canonical_url_hash=hashlib.sha256(canonical.encode()).hexdigest(),
        description_text=description,
        published_at=first_seen_at or NOW - timedelta(hours=1),
        first_seen_at=first_seen_at or NOW,
        language="en",
        is_preprint=False,
        source_id="source-1",
        source_name="Source",
        source_weight=0.8,
        source_categories=("international",),
    )


CONFIG = DedupeConfig(
    fuzzy_title_threshold=92,
    cosine_threshold=0.85,
    window_hours=72,
    max_candidates=400,
)


def test_identical_titles_cluster() -> None:
    clusters = cluster_articles(
        (
            _article("a", "Portugal approves new offshore wind farm"),
            _article(
                "b", "Portugal approves new offshore wind farm", url="https://other.example/b"
            ),
        ),
        config=CONFIG,
        now=NOW,
    )
    assert len(clusters) == 1
    assert clusters[0].member_ids == ("a", "b")
    assert clusters[0].evidence[0].method == "exact_title"


def test_identical_canonical_urls_cluster() -> None:
    clusters = cluster_articles(
        (
            _article("a", "First headline", url="https://example.com/story"),
            _article("b", "Completely different headline", url="https://example.com/story"),
        ),
        config=CONFIG,
        now=NOW,
    )
    assert len(clusters) == 1
    assert clusters[0].evidence[0].method == "canonical_url"


def test_fuzzy_titles_cluster() -> None:
    clusters = cluster_articles(
        (
            _article("a", "Portugal wins the wind energy auction"),
            _article("b", "Portugal wins wind energy auction", url="https://other.example/b"),
        ),
        config=CONFIG,
        now=NOW,
    )
    assert len(clusters) == 1
    assert clusters[0].evidence[0].method == "fuzzy_title"
    assert clusters[0].evidence[0].similarity >= 0.92


def test_shared_description_clusters_without_title_similarity() -> None:
    shared = (
        "Offshore wind turbine blade inspection with an autonomous drone carrying lidar "
        "sensors for surface defect detection during operation and maintenance campaigns "
        "at sea using robust navigation and state estimation"
    )
    clusters = cluster_articles(
        (
            _article("a", "Alpha", description=shared),
            _article("b", "Zeta", description=shared, url="https://other.example/b"),
        ),
        config=CONFIG.model_copy(update={"title_weight": 0.2, "description_weight": 0.8}),
        now=NOW,
    )
    assert len(clusters) == 1
    assert clusters[0].evidence[0].method == "tfidf_cosine"
    assert clusters[0].evidence[0].similarity >= 0.85


def test_unrelated_stories_stay_separate() -> None:
    clusters = cluster_articles(
        (
            _article("a", "Wind turbine blade inspection", description="Offshore maintenance"),
            _article("b", "Satellite launch delayed", description="Ariane weather"),
        ),
        config=CONFIG,
        now=NOW,
    )
    assert len(clusters) == 2


def test_articles_outside_the_window_are_ignored() -> None:
    old = _article("old", "Old story", first_seen_at=NOW - timedelta(hours=100))
    clusters = cluster_articles((old,), config=CONFIG, now=NOW)
    assert clusters == ()


def test_clustering_is_order_independent() -> None:
    first = _article("a", "Portugal approves new offshore wind farm")
    second = _article(
        "b", "Portugal approves new offshore wind farm", url="https://other.example/b"
    )
    third = _article("c", "Satellite launch delayed", url="https://third.example/c")
    forward = cluster_articles((first, second, third), config=CONFIG, now=NOW)
    backward = cluster_articles((third, second, first), config=CONFIG, now=NOW)
    assert [(c.id, c.member_ids) for c in forward] == [(c.id, c.member_ids) for c in backward]


def test_representative_is_the_earliest_then_lowest_id() -> None:
    early = _article("z", "Same story", first_seen_at=NOW - timedelta(hours=2))
    late = _article("a", "Same story", first_seen_at=NOW - timedelta(hours=1))
    clusters = cluster_articles((late, early), config=CONFIG, now=NOW)
    assert clusters[0].representative_article_id == "z"


def test_with_representative_validates_membership() -> None:
    clusters = cluster_articles((_article("a", "Only story"),), config=CONFIG, now=NOW)
    updated = with_representative(clusters[0], "a")
    assert updated.representative_article_id == "a"
    try:
        with_representative(clusters[0], "missing")
    except ValueError:
        pass
    else:  # pragma: no cover - defensive
        raise AssertionError("expected ValueError for a non-member")
