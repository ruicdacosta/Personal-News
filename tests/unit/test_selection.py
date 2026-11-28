"""Selection caps, diversity fallback, history and deterministic ties."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta

from daily_intelligence.configuration import (
    CategoryConfig,
    PublicationSection,
    RankingConfig,
    SelectionConfig,
    Thresholds,
)
from daily_intelligence.processing.records import ArticleRecord
from daily_intelligence.processing.scoring import ArticleScore
from daily_intelligence.processing.selection import (
    SelectionCandidate,
    select_stories,
)
from daily_intelligence.processing.text import normalize_title, title_hash

NOW = datetime(2026, 11, 25, 7, 0, tzinfo=UTC)


def _article(
    article_id: str,
    *,
    source_id: str = "source-1",
    published_at: datetime | None = None,
    source_weight: float = 0.8,
    source_categories: tuple[str, ...] = ("international",),
) -> ArticleRecord:
    title = f"Story {article_id}"
    canonical = f"https://example.com/{article_id}"
    return ArticleRecord(
        id=article_id,
        title=title,
        normalized_title=normalize_title(title),
        title_hash=title_hash(normalize_title(title)),
        canonical_url=canonical,
        canonical_url_hash=hashlib.sha256(canonical.encode()).hexdigest(),
        description_text=None,
        published_at=published_at or NOW - timedelta(hours=1),
        first_seen_at=NOW,
        language="en",
        is_preprint=False,
        source_id=source_id,
        source_name=f"Source {source_id}",
        source_weight=source_weight,
        source_categories=source_categories,
    )


def _category(category_id: str = "international", **overrides: object) -> CategoryConfig:
    values: dict[str, object] = {
        "id": category_id,
        "name": category_id.title(),
        "order": 0,
        "max_age_hours": 48,
        "half_life_hours": 24,
    }
    values.update(overrides)
    return CategoryConfig.model_validate(values)


def _score(article_id: str, category_id: str, value: float) -> ArticleScore:
    components = {
        "relevance": 0.8,
        "freshness": 0.9,
        "source_quality": 0.8,
        "interest": 0.5,
        "novelty": 1.0,
    }
    return ArticleScore(
        article_id=article_id,
        category_id=category_id,
        components=components,
        score=value,
        reasons=("test",),
    )


def _candidate(
    cluster_id: str,
    article: ArticleRecord,
    category: CategoryConfig,
    score: float,
) -> SelectionCandidate:
    return SelectionCandidate(
        cluster_id=cluster_id,
        article=article,
        category=category,
        score=_score(article.id, category.id, score),
    )


def _ranking(**overrides: object) -> RankingConfig:
    values: dict[str, object] = {
        "thresholds": Thresholds(min_score=0),
        "selection": SelectionConfig(max_per_source_per_category=2, allow_diversity_fallback=True),
    }
    values.update(overrides)
    return RankingConfig.model_validate(values)


def _publication(**overrides: object) -> PublicationSection:
    values: dict[str, object] = {
        "max_articles_per_category": 4,
        "max_daily_articles": 32,
    }
    values.update(overrides)
    return PublicationSection.model_validate(values)


def test_category_cap_is_a_ceiling() -> None:
    category = _category(max_articles=1)
    result = select_stories(
        (
            _candidate("c1", _article("a"), category, 90),
            _candidate("c2", _article("b", source_id="source-2"), category, 80),
        ),
        ranking=_ranking(),
        publication=_publication(),
        now=NOW,
    )
    assert result.story_count == 1
    assert result.stories[0].article.id == "a"


def test_a_story_is_selected_only_once() -> None:
    first = _category("international", order=0)
    second = _category("politics", order=2)
    article = _article("a")
    result = select_stories(
        (
            _candidate("c1", article, first, 90),
            _candidate("c1", article, second, 80),
        ),
        ranking=_ranking(),
        publication=_publication(),
        now=NOW,
    )
    assert result.story_count == 1
    assert result.stories[0].category_id == "international"
    assert any(item.reason == "duplicate_story" for item in result.rejected)


def test_source_diversity_cap_then_fallback() -> None:
    category = _category(max_articles=3)
    candidates = tuple(
        _candidate(f"c{index}", _article(f"a{index}"), category, 90 - index) for index in range(3)
    )
    capped = select_stories(
        candidates,
        ranking=_ranking(
            selection=SelectionConfig(max_per_source_per_category=1, allow_diversity_fallback=False)
        ),
        publication=_publication(),
        now=NOW,
    )
    assert capped.story_count == 1

    # The diversity fallback must not re-add stories from a source that already
    # hit its per-source ceiling.
    fallback = select_stories(
        candidates,
        ranking=_ranking(
            selection=SelectionConfig(max_per_source_per_category=1, allow_diversity_fallback=True)
        ),
        publication=_publication(),
        now=NOW,
    )
    assert fallback.story_count == 1
    assert fallback.stories[0].article.id == "a0"
    assert not any(story.reason == "diversity_fallback" for story in fallback.stories)


def test_source_only_category_keeps_latest_story_per_source() -> None:
    category = _category(
        source_only=True,
        max_articles=4,
        max_per_source=1,
        max_age_hours=336,
        half_life_hours=168,
    )
    older = _article(
        "a1",
        source_id="yt-1",
        published_at=NOW - timedelta(hours=48),
        source_categories=(category.id,),
    )
    newer = _article(
        "a2",
        source_id="yt-1",
        published_at=NOW - timedelta(hours=2),
        source_categories=(category.id,),
    )
    other = _article(
        "a3",
        source_id="yt-2",
        published_at=NOW - timedelta(hours=1),
        source_categories=(category.id,),
    )
    result = select_stories(
        (
            _candidate("c1", older, category, 90),
            _candidate("c2", newer, category, 80),
            _candidate("c3", other, category, 70),
        ),
        ranking=_ranking(),
        publication=_publication(),
        now=NOW,
    )
    assert result.story_count == 2
    by_source = {story.article.source_id: story for story in result.stories}
    assert by_source["yt-1"].article.id == "a2"
    assert by_source["yt-2"].article.id == "a3"


def test_below_min_score_is_rejected() -> None:
    category = _category()
    result = select_stories(
        (_candidate("c1", _article("a"), category, 40),),
        ranking=_ranking(thresholds=Thresholds(min_score=55)),
        publication=_publication(),
        now=NOW,
    )
    assert result.story_count == 0
    assert result.rejected[0].reason == "below_min_score:40.00"


def test_category_min_score_overrides_the_global_one() -> None:
    category = _category(min_score=30)
    result = select_stories(
        (_candidate("c1", _article("a"), category, 40),),
        ranking=_ranking(thresholds=Thresholds(min_score=55)),
        publication=_publication(),
        now=NOW,
    )
    assert result.story_count == 1


def test_old_stories_are_rejected_by_category_age() -> None:
    category = _category(max_age_hours=24)
    old = _article("a", published_at=NOW - timedelta(hours=30))
    result = select_stories(
        (_candidate("c1", old, category, 90),),
        ranking=_ranking(),
        publication=_publication(),
        now=NOW,
    )
    assert result.story_count == 0
    assert result.rejected[0].reason.startswith("older_than_category_limit")


def test_history_suppression_removes_a_cluster() -> None:
    category = _category()
    result = select_stories(
        (_candidate("c1", _article("a"), category, 90),),
        ranking=_ranking(),
        publication=_publication(),
        now=NOW,
        suppressed_clusters=frozenset({"c1"}),
    )
    assert result.story_count == 0
    assert result.rejected[0].reason == "suppressed_by_history"


def test_edition_capacity_is_respected() -> None:
    first = _category("international", order=0)
    second = _category("politics", order=2)
    result = select_stories(
        (
            _candidate("c1", _article("a"), first, 90),
            _candidate("c2", _article("b", source_id="source-2"), second, 80),
        ),
        ranking=_ranking(),
        publication=_publication(max_daily_articles=1),
        now=NOW,
    )
    assert result.story_count == 1
    assert any(item.reason == "edition_capacity_reached" for item in result.rejected)


def test_ties_prefer_newer_then_heavier_source() -> None:
    category = _category(max_articles=1)
    older = _article("a", published_at=NOW - timedelta(hours=5))
    newer = _article("b", source_id="source-2", published_at=NOW - timedelta(hours=1))
    result = select_stories(
        (
            _candidate("c1", older, category, 80),
            _candidate("c2", newer, category, 80),
        ),
        ranking=_ranking(),
        publication=_publication(),
        now=NOW,
    )
    assert result.stories[0].article.id == "b"


def test_category_order_and_rank_are_stable() -> None:
    first = _category("international", order=0)
    second = _category("politics", order=2)
    result = select_stories(
        (
            _candidate("c1", _article("a"), second, 90),
            _candidate("c2", _article("b"), first, 80),
            _candidate("c3", _article("c", source_id="source-2"), first, 85),
        ),
        ranking=_ranking(),
        publication=_publication(),
        now=NOW,
    )
    assert [(story.category_id, story.rank, story.article.id) for story in result.stories] == [
        ("international", 1, "c"),
        ("international", 2, "b"),
        ("politics", 1, "a"),
    ]
