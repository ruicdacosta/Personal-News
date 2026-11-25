"""Normalisation of parsed feed entries into storable articles."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta

from daily_intelligence.collectors.feed import ParsedEntry
from daily_intelligence.configuration import SourceConfig
from daily_intelligence.processing.text import (
    content_hash,
    normalize_title,
    strip_html,
    title_hash,
    truncate_words,
)
from daily_intelligence.processing.urls import canonicalize_url, url_hash

MAX_DESCRIPTION_HTML = 8000
MAX_DESCRIPTION_TEXT = 4000


@dataclass(frozen=True)
class NormalizedArticle:
    article_id: str
    canonical_url: str
    canonical_url_hash: str
    original_url: str
    title: str
    normalized_title: str
    title_hash: str
    description_html: str | None
    description_text: str | None
    authors: tuple[str, ...]
    tags: tuple[str, ...]
    language: str | None
    published_at: datetime
    published_at_source: str
    updated_at_feed: datetime | None
    image_url: str | None
    doi: str | None
    arxiv_id: str | None
    is_preprint: bool
    source_type: str
    guid: str | None
    guid_hash: str | None
    content_hash: str


def normalize_language(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = value.strip().replace("_", "-")
    if not cleaned or len(cleaned) > 12:
        return None
    parts = cleaned.split("-")
    if len(parts[0]) != 2 or not parts[0].isalpha():
        return None
    primary = parts[0].lower()
    if len(parts) > 1 and len(parts[1]) == 2 and parts[1].isalpha():
        return f"{primary}-{parts[1].upper()}"
    return primary


def _resolve_timestamp(
    entry: ParsedEntry, now: datetime, future_tolerance_hours: float
) -> tuple[datetime, str]:
    tolerance = timedelta(hours=future_tolerance_hours)
    for value, provenance in (
        (entry.published_at, "feed"),
        (entry.updated_at, "updated"),
    ):
        if value is None:
            continue
        if value > now + tolerance:
            # A timestamp in the future is almost always a publisher error.
            return now, "future_rejected"
        return value, provenance
    return now, "first_seen"


def normalize_entry(
    entry: ParsedEntry,
    source: SourceConfig,
    *,
    now: datetime,
    future_tolerance_hours: float,
) -> NormalizedArticle | None:
    """Convert one parsed entry, returning ``None`` when it is unusable."""
    original_url = entry.link or (entry.guid if (entry.guid or "").startswith("http") else None)
    canonical = canonicalize_url(original_url)
    if canonical is None:
        return None
    title = truncate_words(strip_html(entry.title), 500)
    if not title:
        return None

    published_at, provenance = _resolve_timestamp(entry, now, future_tolerance_hours)
    description_text = truncate_words(strip_html(entry.summary_html), MAX_DESCRIPTION_TEXT) or None
    description_html = (
        truncate_words(entry.summary_html, MAX_DESCRIPTION_HTML) if entry.summary_html else None
    )
    normalized = normalize_title(title)

    return NormalizedArticle(
        article_id=url_hash(canonical)[:32],
        canonical_url=canonical,
        canonical_url_hash=url_hash(canonical),
        original_url=original_url or canonical,
        title=title,
        normalized_title=normalized,
        title_hash=title_hash(normalized),
        description_html=description_html,
        description_text=description_text,
        authors=entry.authors,
        tags=entry.tags,
        language=normalize_language(entry.language) or normalize_language(source.language),
        published_at=published_at,
        published_at_source=provenance,
        updated_at_feed=entry.updated_at,
        image_url=entry.image_url,
        doi=entry.doi,
        arxiv_id=entry.arxiv_id,
        is_preprint=entry.is_preprint,
        source_type=source.type,
        guid=entry.guid,
        guid_hash=entry.guid_hash,
        content_hash=content_hash(title, description_text, canonical),
    )


def normalize_entries(
    entries: tuple[ParsedEntry, ...],
    source: SourceConfig,
    *,
    now: datetime,
    future_tolerance_hours: float,
) -> tuple[NormalizedArticle, ...]:
    """Normalise entries and drop repeats of the same canonical URL in one feed."""
    seen: set[str] = set()
    result: list[NormalizedArticle] = []
    for entry in entries:
        article = normalize_entry(
            entry, source, now=now, future_tolerance_hours=future_tolerance_hours
        )
        if article is None:
            continue
        if article.canonical_url_hash in seen:
            continue
        seen.add(article.canonical_url_hash)
        result.append(article)
    return tuple(result)


def article_fingerprint(article: NormalizedArticle) -> str:
    """Stable identity used for cross-edition suppression."""
    return hashlib.sha256(
        f"{article.title_hash}|{article.canonical_url_hash}".encode()
    ).hexdigest()[:32]
