"""Safe RSS/Atom parsing.

``feedparser`` is tolerant by design; the unsafe parts of XML (DTD and entity
declarations) are rejected before it runs. Entries are converted into plain
dataclasses so nothing downstream depends on feedparser's dict quirks.
"""

from __future__ import annotations

import hashlib
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urljoin

import feedparser

from daily_intelligence.errors import ParseError
from daily_intelligence.processing.text import normalize_unicode, truncate_words
from daily_intelligence.processing.urls import is_safe_link

MAX_TITLE_LENGTH = 500
MAX_SUMMARY_LENGTH = 8000
MAX_AUTHORS = 6
MAX_TAGS = 20
MAX_GUID_LENGTH = 1000

_ARXIV_ID = re.compile(
    r"arxiv\.org/(?:abs|pdf)/([A-Za-z\-]+(?:\.[A-Z]{2})?/\d{7}|\d{4}\.\d{4,5})(?:v\d+)?",
    re.IGNORECASE,
)
_DOI = re.compile(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+\b")


@dataclass(frozen=True)
class ParsedEntry:
    title: str
    link: str | None
    guid: str | None
    guid_hash: str | None
    summary_html: str | None
    published_at: datetime | None
    updated_at: datetime | None
    authors: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    language: str | None = None
    image_url: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    is_preprint: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class ParsedFeed:
    title: str
    language: str | None
    version: str | None
    entries: tuple[ParsedEntry, ...]
    bozo_reason: str | None = None

    @property
    def is_empty(self) -> bool:
        return not self.entries


def _struct_to_datetime(value: object) -> datetime | None:
    if isinstance(value, time.struct_time):
        return _components_to_datetime(value)
    if isinstance(value, tuple) and len(value) >= 6:
        return _components_to_datetime(value)
    return None


def _components_to_datetime(value: Sequence[Any]) -> datetime | None:
    try:
        return datetime(
            int(value[0]),
            int(value[1]),
            int(value[2]),
            int(value[3]),
            int(value[4]),
            int(value[5]),
            tzinfo=UTC,
        )
    except (TypeError, ValueError):
        return None


def _clean(value: object, limit: int) -> str | None:
    if value is None:
        return None
    text = normalize_unicode(str(value))
    if not text:
        return None
    return truncate_words(text, limit)


def _entry_guid(entry: dict[str, object]) -> str | None:
    raw = entry.get("id") or entry.get("guid")
    if not raw:
        return None
    text = normalize_unicode(str(raw))[:MAX_GUID_LENGTH]
    return text or None


def _entry_link(entry: dict[str, object]) -> str | None:
    link = entry.get("link")
    if link:
        return str(link)
    links = entry.get("links")
    if isinstance(links, list):
        for candidate in links:
            if not isinstance(candidate, dict):
                continue
            if candidate.get("rel") == "alternate" and candidate.get("href"):
                return str(candidate["href"])
    return None


def _entry_summary(entry: dict[str, object]) -> str | None:
    summary = entry.get("summary") or entry.get("description")
    if summary:
        return truncate_words(str(summary), MAX_SUMMARY_LENGTH)
    content = entry.get("content")
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("value"):
                return truncate_words(str(block["value"]), MAX_SUMMARY_LENGTH)
    return None


def _entry_authors(entry: dict[str, object]) -> tuple[str, ...]:
    names: list[str] = []
    authors = entry.get("authors")
    if isinstance(authors, list):
        for author in authors:
            if isinstance(author, dict):
                name = author.get("name")
                if name:
                    names.append(normalize_unicode(str(name)))
    if not names and entry.get("author"):
        names.append(normalize_unicode(str(entry["author"])))
    deduped: list[str] = []
    for name in names:
        cleaned = truncate_words(name, 120)
        if cleaned and cleaned not in deduped:
            deduped.append(cleaned)
    return tuple(deduped[:MAX_AUTHORS])


def _entry_tags(entry: dict[str, object]) -> tuple[str, ...]:
    tags: list[str] = []
    raw_tags = entry.get("tags")
    if isinstance(raw_tags, list):
        for tag in raw_tags:
            if isinstance(tag, dict) and tag.get("term"):
                term = truncate_words(normalize_unicode(str(tag["term"])), 60)
                if term and term not in tags:
                    tags.append(term)
    return tuple(tags[:MAX_TAGS])


class _FirstImageParser(HTMLParser):
    """Collect the first image source from an HTML fragment."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.src: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.src is not None or tag.lower() != "img":
            return
        values = {key.lower(): value for key, value in attrs if value}
        for key in ("src", "data-src"):
            candidate = (values.get(key) or "").strip()
            if candidate:
                self.src = candidate
                return


def _entry_summary_image(entry: dict[str, object]) -> str | None:
    """Return the first ``<img>`` URL embedded in the entry's summary/content."""
    fragments: list[object] = [entry.get("summary"), entry.get("description")]
    content = entry.get("content")
    if isinstance(content, list):
        fragments.extend(
            block.get("value")
            for block in content
            if isinstance(block, dict) and block.get("value")
        )
    for fragment in fragments:
        if not isinstance(fragment, str) or "<img" not in fragment.lower():
            continue
        parser = _FirstImageParser()
        parser.feed(fragment)
        if parser.src:
            return parser.src
    return None


def _safe_entry_image(entry: dict[str, object], candidate: object) -> str | None:
    value = str(candidate or "").strip()
    if not value:
        return None
    base = _entry_link(entry)
    if not base:
        guid = str(entry.get("guid") or entry.get("id") or "")
        base = guid if guid.startswith(("http://", "https://")) else None
    resolved = urljoin(base, value) if base else value
    return resolved if is_safe_link(resolved) else None


def _entry_image(entry: dict[str, object]) -> str | None:
    candidates: list[object] = []
    for key in ("media_content", "media_thumbnail"):
        blocks = entry.get(key)
        if isinstance(blocks, list):
            for block in blocks:
                if isinstance(block, dict) and block.get("url"):
                    candidates.append(block["url"])
    links = entry.get("links")
    if isinstance(links, list):
        for candidate in links:
            if not isinstance(candidate, dict):
                continue
            if candidate.get("rel") == "enclosure" and str(candidate.get("type", "")).startswith(
                "image/"
            ):
                candidates.append(candidate.get("href"))
    candidates.append(_entry_summary_image(entry))
    for candidate in candidates:
        resolved = _safe_entry_image(entry, candidate)
        if resolved is not None:
            return resolved
    return None


def _extract_identifiers(
    entry: dict[str, object], summary: str | None
) -> tuple[str | None, str | None]:
    arxiv_id: str | None = None
    doi: str | None = None
    for key in ("arxiv_id", "arxiv_doi", "prism_doi", "doi"):
        value = entry.get(key)
        if value:
            if key.startswith("arxiv") and not arxiv_id:
                arxiv_id = str(value)
            elif not doi:
                doi = str(value)
    candidates = [str(entry.get("id") or ""), str(entry.get("link") or ""), summary or ""]
    for text in candidates:
        if not arxiv_id:
            match = _ARXIV_ID.search(text)
            if match:
                arxiv_id = match.group(1)
        if not doi:
            match = _DOI.search(text)
            if match:
                doi = match.group(0).rstrip(".")
    return doi, arxiv_id


def parse_feed(content: bytes, *, max_entries: int = 100) -> ParsedFeed:
    """Parse a feed document, rejecting unsafe XML constructs."""
    if not content or not content.strip():
        raise ParseError("empty feed document")
    head = content[:8192].lower()
    if b"<!doctype" in head or b"<!entity" in head:
        raise ParseError(
            "feed declares a DTD or entity definition; refusing to parse untrusted XML"
        )

    parsed = feedparser.parse(content)
    entries = list(parsed.entries)
    if not entries and not parsed.get("version"):
        raise ParseError("not a usable RSS/Atom feed: unrecognised document format")
    bozo_reason = None
    if parsed.get("bozo"):
        exception = parsed.get("bozo_exception")
        bozo_reason = str(exception) if exception else "malformed document"
        if not entries:
            raise ParseError(f"not a usable RSS/Atom feed: {bozo_reason}")

    feed = parsed.get("feed") or {}
    language = _clean(feed.get("language"), 20) if isinstance(feed, dict) else None
    feed_title = ""
    if isinstance(feed, dict):
        feed_title = _clean(feed.get("title"), MAX_TITLE_LENGTH) or ""

    parsed_entries: list[ParsedEntry] = []
    for raw in entries[:max_entries]:
        entry = dict(raw)
        title = _clean(entry.get("title"), MAX_TITLE_LENGTH)
        if not title:
            continue
        guid = _entry_guid(entry)
        summary = _entry_summary(entry)
        doi, arxiv_id = _extract_identifiers(entry, summary)
        published = _struct_to_datetime(entry.get("published_parsed"))
        updated = _struct_to_datetime(entry.get("updated_parsed"))
        parsed_entries.append(
            ParsedEntry(
                title=title,
                link=_entry_link(entry),
                guid=guid,
                guid_hash=(hashlib.sha256(guid.encode("utf-8")).hexdigest()[:32] if guid else None),
                summary_html=summary,
                published_at=published,
                updated_at=updated,
                authors=_entry_authors(entry),
                tags=_entry_tags(entry),
                language=_clean(entry.get("language"), 20) or language,
                image_url=_entry_image(entry),
                doi=doi,
                arxiv_id=arxiv_id,
                is_preprint=arxiv_id is not None,
            )
        )

    return ParsedFeed(
        title=feed_title,
        language=language,
        version=str(parsed.get("version") or "") or None,
        entries=tuple(parsed_entries),
        bozo_reason=bozo_reason,
    )
