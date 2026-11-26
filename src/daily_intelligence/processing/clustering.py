"""Deterministic story clustering.

Escalation order: canonical URL, exact normalised title, fuzzy title
(RapidFuzz token-set ratio), then TF-IDF cosine over title + description.

Clusters are grown greedily. A candidate is compared with each existing
cluster's representative and a bounded number of its earliest members, which
lets genuinely equivalent stories merge without allowing long transitive
chains. Input order is fixed by ``(first_seen_at, id)`` and the representative
is chosen by the caller, so the result is reproducible.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from rapidfuzz.fuzz import token_set_ratio

from daily_intelligence.configuration import DedupeConfig
from daily_intelligence.processing.records import ArticleRecord
from daily_intelligence.processing.similarity import TfidfIndex, weighted_terms

KEY_MEMBERS = 3


@dataclass(frozen=True)
class ClusterMember:
    article_id: str
    matched_article_id: str
    similarity: float
    method: str


@dataclass(frozen=True)
class StoryCluster:
    id: str
    member_ids: tuple[str, ...]
    representative_article_id: str
    evidence: tuple[ClusterMember, ...]

    @property
    def member_count(self) -> int:
        return len(self.member_ids)


def _similarity(
    left: ArticleRecord,
    right: ArticleRecord,
    *,
    index: TfidfIndex,
    left_index: int,
    right_index: int,
    config: DedupeConfig,
) -> tuple[float, str]:
    if left.canonical_url_hash == right.canonical_url_hash:
        return 1.0, "canonical_url"
    if left.title_hash == right.title_hash:
        return 1.0, "exact_title"

    ratio = token_set_ratio(left.normalized_title, right.normalized_title) / 100.0
    if ratio * 100.0 >= config.fuzzy_title_threshold:
        return min(1.0, ratio), "fuzzy_title"

    cosine = index.similarity(left_index, right_index)
    if cosine >= config.cosine_threshold:
        return cosine, "tfidf_cosine"
    return 0.0, "none"


def _cluster_id(member_ids: list[str]) -> str:
    digest = hashlib.sha256("|".join(sorted(member_ids)).encode("utf-8")).hexdigest()
    return digest[:16]


def cluster_articles(
    articles: tuple[ArticleRecord, ...],
    *,
    config: DedupeConfig,
    now: datetime,
) -> tuple[StoryCluster, ...]:
    window_start = now - timedelta(hours=config.window_hours)
    ordered = sorted(
        (article for article in articles if article.first_seen_at >= window_start),
        key=lambda article: (article.first_seen_at, article.id),
    )[: config.max_candidates]
    if not ordered:
        return ()

    index = TfidfIndex(
        [
            weighted_terms(
                article.title,
                article.description_text,
                title_weight=config.title_weight,
                description_weight=config.description_weight,
            )
            for article in ordered
        ]
    )

    drafts: list[list[int]] = []
    evidence: list[list[ClusterMember]] = []
    for position, article in enumerate(ordered):
        best_cluster: int | None = None
        best_similarity = 0.0
        best_method = "none"
        best_match: str | None = None
        for cluster_index, members in enumerate(drafts):
            representative = members[0]
            candidates = [representative, *members[1 : 1 + KEY_MEMBERS]]
            for candidate in candidates:
                similarity, method = _similarity(
                    article,
                    ordered[candidate],
                    index=index,
                    left_index=position,
                    right_index=candidate,
                    config=config,
                )
                if similarity > best_similarity:
                    best_similarity = similarity
                    best_method = method
                    best_cluster = cluster_index
                    best_match = ordered[candidate].id
        if best_cluster is not None and best_similarity > 0.0 and best_match is not None:
            drafts[best_cluster].append(position)
            evidence[best_cluster].append(
                ClusterMember(
                    article_id=article.id,
                    matched_article_id=best_match,
                    similarity=round(best_similarity, 6),
                    method=best_method,
                )
            )
        else:
            drafts.append([position])
            evidence.append([])

    clusters: list[StoryCluster] = []
    for members, member_evidence in zip(drafts, evidence, strict=True):
        member_ids = [ordered[position].id for position in members]
        clusters.append(
            StoryCluster(
                id=_cluster_id(member_ids),
                member_ids=tuple(member_ids),
                representative_article_id=member_ids[0],
                evidence=tuple(member_evidence),
            )
        )
    return tuple(clusters)


def with_representative(cluster: StoryCluster, article_id: str) -> StoryCluster:
    if article_id not in cluster.member_ids:
        raise ValueError("representative must belong to the cluster")
    return StoryCluster(
        id=cluster.id,
        member_ids=cluster.member_ids,
        representative_article_id=article_id,
        evidence=cluster.evidence,
    )
