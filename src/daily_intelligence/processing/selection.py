"""Deterministic greedy story selection.

Candidates are ``(cluster, category)`` pairs. They are ordered by score, then
recency, source weight, category order and article id, so ties never depend on
dictionary or database row order. A cluster can be selected at most once, which
guarantees one appearance per edition; a story therefore lands in its
best-scoring category that still has room.

Caps are ceilings, never quotas. The first pass enforces the per-source cap. If
``allow_diversity_fallback`` is on and a category still has room, a second pass
may add another story from an unused source and records the fallback reason. Source-only
categories accept at most one story per associated source, always the latest.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from daily_intelligence.configuration import CategoryConfig, PublicationSection, RankingConfig
from daily_intelligence.processing.records import ArticleRecord
from daily_intelligence.processing.scoring import ArticleScore


@dataclass(frozen=True)
class SelectionCandidate:
    cluster_id: str
    article: ArticleRecord
    category: CategoryConfig
    score: ArticleScore
    alternate_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class SelectedStory:
    cluster_id: str
    article: ArticleRecord
    category_id: str
    category_order: int
    rank: int
    score: float
    reason: str | None
    alternate_urls: tuple[str, ...] = ()


@dataclass(frozen=True)
class RejectedCandidate:
    article_id: str
    category_id: str
    reason: str


@dataclass(frozen=True)
class SelectionResult:
    stories: tuple[SelectedStory, ...]
    rejected: tuple[RejectedCandidate, ...]
    category_counts: dict[str, int]

    @property
    def story_count(self) -> int:
        return len(self.stories)


def _sort_key(candidate: SelectionCandidate) -> tuple[float, float, float, int, str]:
    return (
        -candidate.score.score,
        -candidate.article.published_at.timestamp(),
        -candidate.article.source_weight,
        candidate.category.order,
        candidate.article.id,
    )


def select_stories(
    candidates: tuple[SelectionCandidate, ...],
    *,
    ranking: RankingConfig,
    publication: PublicationSection,
    now: datetime,
    suppressed_clusters: frozenset[str] = frozenset(),
) -> SelectionResult:
    rejected: dict[tuple[str, str], RejectedCandidate] = {}

    def reject(candidate: SelectionCandidate, reason: str) -> None:
        rejected[(candidate.cluster_id, candidate.category.id)] = RejectedCandidate(
            article_id=candidate.article.id,
            category_id=candidate.category.id,
            reason=reason,
        )

    eligible: list[SelectionCandidate] = []
    for candidate in candidates:
        if candidate.cluster_id in suppressed_clusters:
            reject(candidate, "suppressed_by_history")
            continue
        age_hours = (now - candidate.article.published_at).total_seconds() / 3600.0
        if age_hours > candidate.category.max_age_hours:
            reject(candidate, f"older_than_category_limit:{age_hours:.2f}h")
            continue
        threshold = (
            candidate.category.min_score
            if candidate.category.min_score is not None
            else ranking.thresholds.min_score
        )
        if candidate.score.score < threshold:
            reject(candidate, f"below_min_score:{candidate.score.score:.2f}")
            continue
        eligible.append(candidate)

    eligible.sort(key=_sort_key)

    # Source-only categories (e.g. Video Picks) accept stories from their
    # associated sources alone; when a source delivered several eligible
    # stories, only the latest one may be picked.
    source_only_ids = {c.category.id for c in eligible if c.category.source_only}
    if source_only_ids:
        chosen: dict[tuple[str, str], SelectionCandidate] = {}
        keys: list[tuple[str, str]] = []
        kept: list[SelectionCandidate] = []
        for candidate in eligible:
            if candidate.category.id not in source_only_ids:
                kept.append(candidate)
                continue
            key = (candidate.category.id, candidate.article.source_id)
            if key not in chosen:
                keys.append(key)
            current = chosen.get(key)
            if current is None or candidate.article.published_at > current.article.published_at:
                chosen[key] = candidate
        kept.extend(chosen[key] for key in keys)
        eligible = kept
    eligible.sort(key=_sort_key)

    selected: list[SelectionCandidate] = []
    selected_clusters: set[str] = set()
    fallback_clusters: set[str] = set()
    category_counts: dict[str, int] = {}
    source_counts: dict[tuple[str, str], int] = {}

    def category_cap(category: CategoryConfig) -> int:
        return category.max_articles or publication.max_articles_per_category

    def source_cap(category: CategoryConfig) -> int:
        return category.max_per_source or ranking.selection.max_per_source_per_category

    for candidate in eligible:
        if len(selected) >= publication.max_daily_articles:
            reject(candidate, "edition_capacity_reached")
            continue
        if candidate.cluster_id in selected_clusters:
            reject(candidate, "duplicate_story")
            continue
        category_id = candidate.category.id
        if category_counts.get(category_id, 0) >= category_cap(candidate.category):
            reject(candidate, "category_capacity_reached")
            continue
        key = (category_id, candidate.article.source_id)
        if source_counts.get(key, 0) >= source_cap(candidate.category):
            reject(candidate, "source_diversity_cap")
            continue
        selected.append(candidate)
        selected_clusters.add(candidate.cluster_id)
        rejected.pop((candidate.cluster_id, category_id), None)
        category_counts[category_id] = category_counts.get(category_id, 0) + 1
        source_counts[key] = source_counts.get(key, 0) + 1

    if ranking.selection.allow_diversity_fallback:
        for candidate in eligible:
            if len(selected) >= publication.max_daily_articles:
                break
            if candidate.cluster_id in selected_clusters:
                continue
            category_id = candidate.category.id
            if category_counts.get(category_id, 0) >= category_cap(candidate.category):
                continue
            key = (category_id, candidate.article.source_id)
            if source_counts.get(key, 0) >= source_cap(candidate.category):
                continue
            selected.append(candidate)
            selected_clusters.add(candidate.cluster_id)
            fallback_clusters.add(candidate.cluster_id)
            rejected.pop((candidate.cluster_id, category_id), None)
            category_counts[category_id] = category_counts.get(category_id, 0) + 1
            source_counts[key] = source_counts.get(key, 0) + 1

    by_category: dict[str, list[SelectionCandidate]] = {}
    for candidate in selected:
        by_category.setdefault(candidate.category.id, []).append(candidate)

    stories: list[SelectedStory] = []
    for category_id, items in by_category.items():
        items.sort(key=_sort_key)
        for rank, candidate in enumerate(items, start=1):
            stories.append(
                SelectedStory(
                    cluster_id=candidate.cluster_id,
                    article=candidate.article,
                    category_id=category_id,
                    category_order=candidate.category.order,
                    rank=rank,
                    score=candidate.score.score,
                    reason=(
                        "diversity_fallback" if candidate.cluster_id in fallback_clusters else None
                    ),
                    alternate_urls=candidate.alternate_urls,
                )
            )
    stories.sort(key=lambda story: (story.category_order, story.rank))

    return SelectionResult(
        stories=tuple(stories),
        rejected=tuple(rejected.values()),
        category_counts=dict(category_counts),
    )
