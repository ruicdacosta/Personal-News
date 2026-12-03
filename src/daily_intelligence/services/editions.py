"""Edition freezing and preview assembly.

An edition is an immutable snapshot: stories are copied into
``edition_articles`` and their fingerprints into ``story_history`` when the
edition is created. Re-running preparation for the same local date returns the
existing edition instead of recomputing it, so a restart cannot change what is
about to be published.

``preview`` deliberately does not write an edition or history rows. It may run
the processing pipeline (which refreshes derived classifications and clusters),
but delivery history is untouched.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal

from daily_intelligence.configuration import Configuration
from daily_intelligence.database.repository import Repository
from daily_intelligence.processing.selection import SelectedStory
from daily_intelligence.processing.urls import is_safe_link
from daily_intelligence.publishers.discord import (
    Badge,
    DigestCategory,
    DigestEdition,
    DigestStory,
    DiscordMessage,
    build_digest_messages,
)
from daily_intelligence.services.processing import ProcessingService
from daily_intelligence.utils.clock import Clock, SystemClock
from daily_intelligence.utils.timeutil import (
    at_local_time,
    format_utc,
    local_date_of,
    parse_time_of_day,
    parse_utc,
)

EXCERPT_SNAPSHOT_CHARS = 600


@dataclass(frozen=True)
class EditionResult:
    edition: dict[str, Any]
    created: bool
    message_count: int


@dataclass(frozen=True)
class EditionView:
    edition: dict[str, Any]
    articles: tuple[dict[str, Any], ...]
    digest: DigestEdition
    messages: tuple[DiscordMessage, ...]


@dataclass(frozen=True)
class _PreparedEdition:
    edition: dict[str, Any]
    articles: tuple[dict[str, Any], ...]
    history: tuple[dict[str, Any], ...]
    digest: DigestEdition
    categories: tuple[DigestCategory, ...]
    messages: tuple[DiscordMessage, ...]


def parse_edition_date(value: str) -> date:
    """Parse ``YYYY-MM-DD``, rejecting anything else."""
    if len(value) != 10:
        raise ValueError(f"edition date must be YYYY-MM-DD, got {value!r}")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"edition date must be YYYY-MM-DD, got {value!r}") from exc


def _age_reference(prepared_at: datetime, published: tuple[datetime, ...]) -> datetime:
    """Reference instant used for the age labels in a digest.

    An edition prepared for an earlier local day can contain articles published
    later (for example when catching up on a missed edition). Using ``prepared_at``
    unchanged would make those ages negative and display a misleading ``1 min``.
    The newest selected publication time is deterministic and edition-local;
    normal editions still use ``prepared_at`` because it is later than every
    article.
    """
    return max((prepared_at, *published))


def _excerpt(description: str | None) -> str | None:
    if not description:
        return None
    text = " ".join(description.split())
    if not text:
        return None
    if len(text) <= EXCERPT_SNAPSHOT_CHARS:
        return text
    return text[: EXCERPT_SNAPSHOT_CHARS - 1].rstrip() + "…"


def _safe_alternates(urls: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(sorted({url for url in urls if is_safe_link(url)}))


def _message_kind(value: str) -> Literal["digest", "header", "category"]:
    if value == "header":
        return "header"
    if value == "category":
        return "category"
    return "digest"


def _digest_story(story: SelectedStory, badge: Badge) -> DigestStory:
    article = story.article
    return DigestStory(
        title=article.title,
        url=article.original_url or article.canonical_url,
        source_name=article.source_name,
        published_at=article.published_at,
        description=_excerpt(article.description_text),
        language=article.language,
        is_preprint=article.is_preprint,
        alternate_urls=_safe_alternates(story.alternate_urls),
        image_url=article.image_url,
        badge=badge,
        rank=story.rank,
    )


def _story_badge(story: SelectedStory, known: frozenset[str]) -> Badge:
    if story.article.fingerprint in known or story.article.revised_at is not None:
        return "update"
    return "new"


def _stored_badge(value: object) -> Badge | None:
    if value == "new":
        return "new"
    if value == "update":
        return "update"
    return None


def outbox_rows(
    edition_id: str, messages: tuple[DiscordMessage, ...]
) -> tuple[dict[str, Any], ...]:
    """Convert built payloads into ``delivery_messages`` insert rows."""
    rows: list[dict[str, Any]] = []
    for message in messages:
        rows.append(
            {
                "id": f"{edition_id}-{message.message_index:02d}",
                "message_index": message.message_index,
                "kind": message.kind,
                "category_id": message.category_id,
                "payload_json": json.dumps(
                    message.payload,
                    sort_keys=True,
                    separators=(",", ":"),
                    ensure_ascii=False,
                ),
                "payload_hash": message.payload_hash,
            }
        )
    return tuple(rows)


class EditionService:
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

    # -- public API ---------------------------------------------------------

    def prepare(
        self, *, now: datetime | None = None, edition_date: str | None = None
    ) -> EditionResult:
        """Freeze the edition for ``edition_date`` (default: today locally)."""
        prepared_at = now or self._clock.now()
        day = self._resolve_date(edition_date, prepared_at)
        date_text = day.isoformat()
        alias = self._config.settings.publication.destination_alias

        existing = self._repository.edition_for(alias, date_text)
        if existing is not None:
            return EditionResult(
                edition=existing,
                created=False,
                message_count=len(self._repository.outbox(existing["id"])),
            )

        report = ProcessingService(self._config, self._repository, clock=self._clock).run(
            now=prepared_at
        )
        prepared = self._build(prepared_at, day, report.selection.stories)
        created = self._repository.insert_edition(
            prepared.edition,
            articles=prepared.articles,
            history=prepared.history,
        )
        if not created:
            existing = self._repository.edition_for(alias, date_text)
            if existing is None:  # pragma: no cover - defensive
                raise RuntimeError("edition disappeared during preparation")
            return EditionResult(
                edition=existing,
                created=False,
                message_count=len(self._repository.outbox(existing["id"])),
            )

        self._repository.insert_outbox(
            prepared.edition["id"],
            self._outbox_rows(prepared),
            now=prepared_at,
        )
        return EditionResult(
            edition=prepared.edition,
            created=True,
            message_count=len(prepared.messages),
        )

    def preview(
        self, *, now: datetime | None = None, edition_date: str | None = None
    ) -> EditionView:
        """Return the frozen edition when it exists, otherwise a transient one."""
        prepared_at = now or self._clock.now()
        day = self._resolve_date(edition_date, prepared_at)
        date_text = day.isoformat()

        existing = self.load(date_text)
        if existing is not None:
            return existing

        report = ProcessingService(self._config, self._repository, clock=self._clock).run(
            now=prepared_at
        )
        prepared = self._build(prepared_at, day, report.selection.stories)
        return EditionView(
            edition=prepared.edition,
            articles=prepared.articles,
            digest=prepared.digest,
            messages=prepared.messages,
        )

    def load(self, edition_date: str) -> EditionView | None:
        """Load a frozen edition and prefer its immutable outbox payloads."""
        date_text = parse_edition_date(edition_date).isoformat()
        edition = self._repository.edition_by_date(date_text)
        if edition is None:
            return None
        rows = self._repository.edition_articles(edition["id"])
        digest, categories = self._digest_from_rows(edition, rows)
        outbox = self._repository.outbox(edition["id"])
        if outbox:
            messages = tuple(
                DiscordMessage(
                    message_index=int(row["message_index"]),
                    kind=_message_kind(str(row["kind"])),
                    category_id=row["category_id"],
                    payload=json.loads(row["payload_json"]),
                    payload_hash=str(row["payload_hash"]),
                )
                for row in outbox
            )
        else:
            messages = build_digest_messages(
                digest,
                categories,
                footer_prefix=self._footer_prefix,
                username=self._username,
                now=self._age_reference_for_rows(edition, rows),
                include_images=self._include_images,
            )
        return EditionView(edition=edition, articles=rows, digest=digest, messages=messages)

    def expected_messages(self, edition_date: str) -> tuple[DiscordMessage, ...]:
        """Rebuild the payloads a frozen edition should have in its outbox."""
        date_text = parse_edition_date(edition_date).isoformat()
        edition = self._repository.edition_by_date(date_text)
        if edition is None:
            return ()
        rows = self._repository.edition_articles(edition["id"])
        digest, categories = self._digest_from_rows(edition, rows)
        return build_digest_messages(
            digest,
            categories,
            footer_prefix=self._footer_prefix,
            username=self._username,
            now=self._age_reference_for_rows(edition, rows),
            include_images=self._include_images,
        )

    # -- internals ----------------------------------------------------------

    @staticmethod
    def _age_reference_for_rows(
        edition: dict[str, Any], rows: tuple[dict[str, Any], ...]
    ) -> datetime:
        published = tuple(
            parse_utc(str(row["published_at_snapshot"]))
            for row in rows
            if row["published_at_snapshot"]
        )
        return _age_reference(parse_utc(str(edition["prepared_at"])), published)

    @property
    def _footer_prefix(self) -> str:
        return self._config.settings.publication.discord.footer_prefix

    @property
    def _username(self) -> str:
        return self._config.settings.publication.discord.username

    @property
    def _include_images(self) -> bool:
        return self._config.settings.publication.include_images

    def _resolve_date(self, edition_date: str | None, now: datetime) -> date:
        if edition_date is not None:
            return parse_edition_date(edition_date)
        return local_date_of(now, self._config.timezone)

    def _build(
        self,
        prepared_at: datetime,
        day: date,
        stories: tuple[SelectedStory, ...],
    ) -> _PreparedEdition:
        alias = self._config.settings.publication.destination_alias
        date_text = day.isoformat()
        edition_id = (
            f"{date_text}-{hashlib.sha256(f'{alias}|{date_text}'.encode()).hexdigest()[:8]}"
        )
        scheduled = at_local_time(
            day,
            parse_time_of_day(self._config.settings.scheduler.publication_time),
            self._config.timezone,
        )
        cutoff = self._repository.latest_collection_started_at() or prepared_at
        if cutoff > prepared_at:
            cutoff = prepared_at
        healthy, failed = self._repository.source_health_counts()

        known = self._repository.known_story_fingerprints(
            tuple(story.article.fingerprint for story in stories)
        )
        badges = {story.article.id: _story_badge(story, known) for story in stories}
        categories = self._digest_categories(stories, badges)
        digest = DigestEdition(
            id=edition_id,
            edition_date=date_text,
            story_count=len(stories),
            category_count=len(categories),
            source_healthy_count=healthy,
            source_failed_count=failed,
            degraded=failed > 0,
            app_name=self._config.settings.app.name,
        )
        age_reference = _age_reference(
            prepared_at, tuple(story.article.published_at for story in stories)
        )
        messages = build_digest_messages(
            digest,
            categories,
            footer_prefix=self._footer_prefix,
            username=self._username,
            now=age_reference,
            include_images=self._include_images,
        )
        articles = tuple(self._article_row(story, badges[story.article.id]) for story in stories)
        history = tuple(self._history_row(story, date_text, prepared_at) for story in stories)
        edition = {
            "id": edition_id,
            "edition_date": date_text,
            "destination": self._config.settings.publication.destination,
            "destination_alias": alias,
            "cutoff_at": format_utc(cutoff),
            "prepared_at": format_utc(prepared_at),
            "scheduled_publish_at": format_utc(scheduled),
            "published_at": None,
            "state": "prepared",
            "story_count": len(stories),
            "article_count": len({story.article.id for story in stories}),
            "source_healthy_count": healthy,
            "source_failed_count": failed,
            "degraded": 1 if failed > 0 else 0,
            "config_version": self._config.version,
            "created_at": format_utc(prepared_at),
            "updated_at": format_utc(prepared_at),
        }
        return _PreparedEdition(
            edition=edition,
            articles=articles,
            history=history,
            digest=digest,
            categories=categories,
            messages=messages,
        )

    def _digest_categories(
        self, stories: tuple[SelectedStory, ...], badges: dict[str, Badge]
    ) -> tuple[DigestCategory, ...]:
        by_category: dict[str, list[DigestStory]] = {}
        for story in stories:
            by_category.setdefault(story.category_id, []).append(
                _digest_story(story, badges[story.article.id])
            )
        categories: list[DigestCategory] = []
        for category in self._config.enabled_categories():
            items = by_category.get(category.id)
            if not items:
                continue
            categories.append(
                DigestCategory(
                    id=category.id,
                    name=category.name,
                    color=category.color,
                    order=category.order,
                    stories=tuple(items),
                )
            )
        return tuple(categories)

    def _article_row(self, story: SelectedStory, badge: Badge) -> dict[str, Any]:
        article = story.article
        alternates = _safe_alternates(story.alternate_urls)
        return {
            "article_id": article.id,
            "category_id": story.category_id,
            "rank": story.rank,
            "score": story.score,
            "title_snapshot": article.title,
            "url_snapshot": article.original_url or article.canonical_url,
            "source_name_snapshot": article.source_name,
            "published_at_snapshot": format_utc(article.published_at),
            "excerpt_snapshot": _excerpt(article.description_text),
            "language": article.language,
            "is_preprint": 1 if article.is_preprint else 0,
            "alternate_links_json": json.dumps(list(alternates)) if alternates else None,
            "image_url_snapshot": article.image_url,
            "badge_snapshot": badge,
        }

    def _history_row(
        self, story: SelectedStory, edition_date: str, now: datetime
    ) -> dict[str, Any]:
        return {
            "fingerprint": story.article.fingerprint,
            "article_id": story.article.id,
            "edition_date": edition_date,
            "category_id": story.category_id,
            "title": story.article.title,
            "created_at": format_utc(now),
        }

    def _outbox_rows(self, prepared: _PreparedEdition) -> tuple[dict[str, Any], ...]:
        return outbox_rows(prepared.edition["id"], prepared.messages)

    def _digest_from_rows(
        self, edition: dict[str, Any], rows: tuple[dict[str, Any], ...]
    ) -> tuple[DigestEdition, tuple[DigestCategory, ...]]:
        fallback_time = parse_utc(edition["prepared_at"])
        by_category: dict[str, list[DigestStory]] = {}
        for row in rows:
            published = (
                parse_utc(row["published_at_snapshot"])
                if row["published_at_snapshot"]
                else fallback_time
            )
            alternates: tuple[str, ...] = ()
            if row["alternate_links_json"]:
                try:
                    alternates = _safe_alternates(
                        tuple(str(item) for item in json.loads(row["alternate_links_json"]))
                    )
                except (TypeError, ValueError):
                    alternates = ()
            by_category.setdefault(str(row["category_id"]), []).append(
                DigestStory(
                    title=str(row["title_snapshot"]),
                    url=str(row["url_snapshot"]),
                    source_name=str(row["source_name_snapshot"]),
                    published_at=published,
                    description=row["excerpt_snapshot"],
                    language=row["language"],
                    is_preprint=bool(row["is_preprint"]),
                    alternate_urls=alternates,
                    image_url=row.get("image_url_snapshot"),
                    badge=_stored_badge(row.get("badge_snapshot")),
                    rank=int(row["rank"]),
                )
            )

        lookup = self._config.category_by_id()
        categories: list[DigestCategory] = []
        for category_id in sorted(
            by_category,
            key=lambda value: (lookup[value].order if value in lookup else 999, value),
        ):
            category = lookup.get(category_id)
            categories.append(
                DigestCategory(
                    id=category_id,
                    name=category.name if category else category_id,
                    color=category.color if category else "#5865F2",
                    order=category.order if category else 999,
                    stories=tuple(by_category[category_id]),
                )
            )
        digest = DigestEdition(
            id=str(edition["id"]),
            edition_date=str(edition["edition_date"]),
            story_count=int(edition["story_count"]),
            category_count=len(categories),
            source_healthy_count=int(edition["source_healthy_count"]),
            source_failed_count=int(edition["source_failed_count"]),
            degraded=bool(edition["degraded"]),
            app_name=self._config.settings.app.name,
        )
        return digest, tuple(categories)


__all__ = [
    "EditionResult",
    "EditionService",
    "EditionView",
    "outbox_rows",
    "parse_edition_date",
]
