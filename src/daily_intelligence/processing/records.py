"""Read models shared by classification, clustering, scoring and selection."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ArticleRecord:
    """One article plus the source that first delivered it.

    An article can have several occurrences. Processing uses the highest-weight
    source deterministically so a story's ``Q`` component and category prior do
    not depend on row order.
    """

    id: str
    title: str
    normalized_title: str
    title_hash: str
    canonical_url: str
    canonical_url_hash: str
    description_text: str | None
    published_at: datetime
    first_seen_at: datetime
    language: str | None
    is_preprint: bool
    source_id: str
    source_name: str
    source_weight: float
    source_categories: tuple[str, ...]
    original_url: str = ""
    image_url: str | None = None
    revised_at: datetime | None = None

    @property
    def fingerprint(self) -> str:
        """Same identity as :func:`daily_intelligence.processing.articles.article_fingerprint`."""
        return hashlib.sha256(f"{self.title_hash}|{self.canonical_url_hash}".encode()).hexdigest()[
            :32
        ]
