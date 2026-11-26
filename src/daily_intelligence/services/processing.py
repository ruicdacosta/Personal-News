"""Processing orchestration: classify, score, cluster and select.

The service is pure with respect to the network: it reads articles and history
from the repository, computes deterministic derived state, persists it, and
returns a report. Phase 4 uses the selected stories to freeze an edition; phase 3
exposes the result through ``explain-score``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from daily_intelligence.configuration import Configuration
from daily_intelligence.database.repository import Repository
from daily_intelligence.processing.classification import (
    CategoryClassification,
    classify_article,
)
from daily_intelligence.processing.clustering import (
    StoryCluster,
    cluster_articles,
    with_representative,
)
from daily_intelligence.processing.scoring import ArticleScore, compute_score
from daily_intelligence.processing.selection import (
    SelectionCandidate,
    SelectionResult,
    select_stories,
)
from daily_intelligence.utils.clock import Clock, SystemClock

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ProcessingReport:
    computed_at: datetime
    candidate_articles: int
    classifications: int
    scores: int
    clusters: int
    suppressed_clusters: int
    selection: SelectionResult = field(repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "computed_at": self.computed_at.isoformat(),
            "candidate_articles": self.candidate_articles,
            "classifications": self.classifications,
            "scores": self.scores,
            "clusters": self.clusters,
            "suppressed_clusters": self.suppressed_clusters,
            "selected_stories": self.selection.story_count,
            "category_counts": self.selection.category_counts,
        }


class ProcessingService:
    def __init__(
        self,
        config: Configuration,
        repository: Repository,
        *,
        clock: Clock | None = None,
    ) -> None:
        self._config = config
        self._repository = repository
        self._clock: Clock = clock or repository.clock or SystemClock()

    def run(self, *, now: datetime | None = None) -> ProcessingReport:
        computed_at = now or self._clock.now()
        categories = self._config.enabled_categories()
        ranking = self._config.ranking
        dedupe = ranking.dedupe

        if not categories:
            empty = select_stories(
                (),
                ranking=ranking,
                publication=self._config.settings.publication,
                now=computed_at,
            )
            return ProcessingReport(computed_at, 0, 0, 0, 0, 0, empty)

        window_hours = max(
            max(category.max_age_hours for category in categories),
            float(dedupe.window_hours),
        )
        articles = self._repository.candidate_articles(
            since=computed_at - timedelta(hours=window_hours),
            limit=dedupe.max_candidates,
        )
        by_id = {article.id: article for article in articles}

        history = self._repository.suppressed_fingerprints(
            since_edition_date=(computed_at - timedelta(days=ranking.history.suppression_days))
            .date()
            .isoformat()
        )
        reference = self._repository.latest_collection_started_at() or (
            computed_at - timedelta(hours=24)
        )

        classifications: list[CategoryClassification] = []
        scores: list[ArticleScore] = []
        score_by_pair: dict[tuple[str, str], ArticleScore] = {}
        accepted_categories: dict[str, list[str]] = {}
        for article in articles:
            accepted_categories[article.id] = []
            for category in categories:
                classification = classify_article(
                    article,
                    category,
                    exclusions=self._config.interests.exclusions,
                    thresholds=ranking.thresholds,
                )
                classifications.append(classification)
                if classification.decision != "accepted":
                    continue
                score = compute_score(
                    article,
                    category,
                    classification,
                    weights=ranking.weights,
                    interest_rules=self._config.interests.interests,
                    now=computed_at,
                    reference=reference,
                    in_history=article.fingerprint in history,
                )
                scores.append(score)
                score_by_pair[(article.id, category.id)] = score
                accepted_categories[article.id].append(category.id)

        clusters = cluster_articles(articles, config=dedupe, now=computed_at)
        category_by_cluster: dict[str, str] = {}
        persisted_clusters: list[StoryCluster] = []
        candidates: list[SelectionCandidate] = []
        suppressed_clusters: set[str] = set()
        category_lookup = self._config.category_by_id()

        for cluster in clusters:
            members = [by_id[member_id] for member_id in cluster.member_ids if member_id in by_id]
            if not members:
                continue
            ranked_members = sorted(
                members,
                key=lambda article: (
                    -max(
                        (
                            score_by_pair[(article.id, category_id)].score
                            for category_id in accepted_categories[article.id]
                        ),
                        default=-1.0,
                    ),
                    article.first_seen_at,
                    article.id,
                ),
            )
            representative = ranked_members[0]
            representative_categories = accepted_categories[representative.id]
            if not representative_categories:
                continue
            representative_category = sorted(
                representative_categories,
                key=lambda category_id: (
                    -score_by_pair[(representative.id, category_id)].score,
                    category_lookup[category_id].order,
                ),
            )[0]
            final_cluster = with_representative(cluster, representative.id)
            persisted_clusters.append(final_cluster)
            category_by_cluster[final_cluster.id] = representative_category
            if any(member.fingerprint in history for member in members):
                suppressed_clusters.add(final_cluster.id)
            alternates = tuple(
                sorted(
                    {
                        by_id[member_id].canonical_url
                        for member_id in cluster.member_ids
                        if member_id in by_id and member_id != representative.id
                    }
                )
            )
            for category_id in representative_categories:
                candidates.append(
                    SelectionCandidate(
                        cluster_id=final_cluster.id,
                        article=representative,
                        category=category_lookup[category_id],
                        score=score_by_pair[(representative.id, category_id)],
                        alternate_urls=alternates,
                    )
                )

        selection = select_stories(
            tuple(candidates),
            ranking=ranking,
            publication=self._config.settings.publication,
            now=computed_at,
            suppressed_clusters=frozenset(suppressed_clusters),
        )

        self._repository.save_classifications(
            classifications,
            config_version=self._config.version,
            now=computed_at,
        )
        self._repository.save_scores(
            scores,
            config_version=self._config.version,
            now=computed_at,
        )
        self._repository.replace_clusters(
            persisted_clusters,
            category_by_cluster=category_by_cluster,
            now=computed_at,
        )

        report = ProcessingReport(
            computed_at=computed_at,
            candidate_articles=len(articles),
            classifications=len(classifications),
            scores=len(scores),
            clusters=len(persisted_clusters),
            suppressed_clusters=len(suppressed_clusters),
            selection=selection,
        )
        logger.info(
            "processing finished",
            extra={
                "candidates": report.candidate_articles,
                "clusters": report.clusters,
                "selected": selection.story_count,
                "category_counts": selection.category_counts,
            },
        )
        return report


__all__ = ["ProcessingReport", "ProcessingService"]
