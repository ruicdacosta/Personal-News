"""Configuration loading, validation and secret resolution.

Precedence: **model defaults < YAML files < environment overrides**.
Secrets are resolved separately from environment variables or mounted files and
are never part of the validated, hashable configuration object.

The loader fails fast with a message that names the offending field. Unknown
keys are rejected rather than silently ignored.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from daily_intelligence.errors import ConfigurationError
from daily_intelligence.utils.timeutil import parse_time_of_day

_ID_PATTERN = r"^[a-z0-9][a-z0-9_]{1,63}$"
_COLOR_PATTERN = r"^#[0-9a-fA-F]{6}$"
_WEBHOOK_PATTERN = re.compile(
    r"https://(?:ptb\.|canary\.)?discord(?:app)?\.com/api/webhooks/\d{5,}/[A-Za-z0-9_\-]{20,}"
)

DEFAULT_CONFIG_FILES = (
    "settings.yaml",
    "feeds.yaml",
    "categories.yaml",
    "interests.yaml",
    "ranking.yaml",
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


def _hhmm(value: str) -> str:
    try:
        parse_time_of_day(value)
    except ValueError as exc:
        raise ValueError(str(exc)) from exc
    return value


class AppSection(_StrictModel):
    name: str = Field(default="Daily Intelligence", min_length=1, max_length=80)
    timezone: str = "Europe/Lisbon"
    language: Literal["en", "pt"] = "en"

    @field_validator("timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError(
                f"unknown timezone {value!r}; use an IANA name such as Europe/Lisbon "
                "and ensure tzdata is installed"
            ) from exc
        return value


class SchedulerSection(_StrictModel):
    collection_interval_minutes: int = Field(default=180, ge=15, le=1440)
    collection_mode: Literal["wall_clock", "elapsed"] = "wall_clock"
    pre_collection_time: str = "06:45"
    preparation_time: str = "06:55"
    publication_time: str = "07:00"
    discord_cleanup_time: str = "07:05"
    recovery_deadline: str = "12:00"
    startup_catchup_max_age_minutes: int = Field(default=240, ge=0, le=1440)
    misfire_grace_seconds: int = Field(default=900, ge=0, le=3600)
    shutdown_grace_seconds: int = Field(default=30, ge=1, le=300)

    _validate_times = field_validator(
        "pre_collection_time",
        "preparation_time",
        "publication_time",
        "discord_cleanup_time",
        "recovery_deadline",
    )(_hhmm)

    @model_validator(mode="after")
    def _consistent_schedule(self) -> SchedulerSection:
        pre = parse_time_of_day(self.pre_collection_time)
        prep = parse_time_of_day(self.preparation_time)
        publish = parse_time_of_day(self.publication_time)
        cleanup = parse_time_of_day(self.discord_cleanup_time)
        deadline = parse_time_of_day(self.recovery_deadline)
        if not pre <= prep <= publish:
            raise ValueError(
                "expected pre_collection_time <= preparation_time <= publication_time, got "
                f"{self.pre_collection_time} / {self.preparation_time} / {self.publication_time}"
            )
        if cleanup <= publish:
            raise ValueError(
                f"discord_cleanup_time ({self.discord_cleanup_time}) must be after "
                f"publication_time ({self.publication_time})"
            )
        if cleanup > deadline:
            raise ValueError(
                f"discord_cleanup_time ({self.discord_cleanup_time}) must be at or before "
                f"recovery_deadline ({self.recovery_deadline})"
            )
        if deadline <= publish:
            raise ValueError(
                f"recovery_deadline ({self.recovery_deadline}) must be after "
                f"publication_time ({self.publication_time})"
            )
        if self.collection_mode == "wall_clock" and 1440 % self.collection_interval_minutes != 0:
            raise ValueError(
                f"collection_interval_minutes={self.collection_interval_minutes} does not divide "
                "1440, so it cannot align to local midnight; use collection_mode: elapsed "
                "or a divisor of 1440 (e.g. 60, 120, 180, 240, 360, 720)"
            )
        return self


class LoggingSection(_StrictModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    format: Literal["json", "text"] = "json"


class DiscordSection(_StrictModel):
    webhook_env: str = "DISCORD_WEBHOOK_URL"
    webhook_file: str | None = None
    test_webhook_env: str = "DISCORD_TEST_WEBHOOK_URL"
    test_webhook_file: str | None = None
    username: str = Field(default="Daily Intelligence", min_length=1, max_length=80)
    request_timeout_seconds: float = Field(default=15.0, gt=0, le=120)
    max_retries: int = Field(default=4, ge=0, le=10)
    retry_base_seconds: float = Field(default=2.0, gt=0, le=60)
    retry_max_seconds: float = Field(default=60.0, gt=0, le=600)
    message_delay_seconds: float = Field(default=1.0, ge=0, le=30)
    footer_prefix: str = Field(default="DI", min_length=1, max_length=16)
    message_retention_days: int = Field(default=7, ge=1, le=365)

    @model_validator(mode="after")
    def _retry_bounds(self) -> DiscordSection:
        if self.retry_max_seconds < self.retry_base_seconds:
            raise ValueError("discord.retry_max_seconds must be >= retry_base_seconds")
        return self


class PublicationSection(_StrictModel):
    enabled: bool = False
    destination: Literal["discord"] = "discord"
    destination_alias: str = Field(default="primary", pattern=r"^[a-z0-9][a-z0-9_-]{0,31}$")
    max_articles_per_category: int = Field(default=4, ge=1, le=50)
    max_daily_articles: int = Field(default=32, ge=1, le=200)
    include_images: bool = False
    discord: DiscordSection = Field(default_factory=DiscordSection)


class CollectionSection(_StrictModel):
    max_workers: int = Field(default=4, ge=1, le=16)
    max_per_host: int = Field(default=2, ge=1, le=8)
    connect_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    request_timeout_seconds: float = Field(default=20.0, gt=0, le=120)
    cycle_deadline_seconds: int = Field(default=300, ge=10, le=3600)
    max_retries: int = Field(default=3, ge=0, le=8)
    retry_base_seconds: float = Field(default=1.0, gt=0, le=60)
    max_retry_after_seconds: int = Field(default=120, ge=0, le=900)
    max_response_bytes: int = Field(default=5 * 1024 * 1024, ge=64 * 1024, le=64 * 1024 * 1024)
    max_redirects: int = Field(default=5, ge=0, le=10)
    max_entries_per_feed: int = Field(default=100, ge=1, le=500)
    user_agent: str = Field(
        default="DailyIntelligence/0.1 (+https://github.com/ruicdacosta/Personal-News)",
        min_length=10,
        max_length=200,
    )
    allow_http: bool = False
    future_tolerance_hours: float = Field(default=2.0, ge=0, le=48)

    @model_validator(mode="after")
    def _sane_timeouts(self) -> CollectionSection:
        if self.connect_timeout_seconds > self.request_timeout_seconds:
            raise ValueError("connect_timeout_seconds must not exceed request_timeout_seconds")
        if self.max_per_host > self.max_workers:
            raise ValueError("max_per_host must not exceed max_workers")
        return self


class StorageSection(_StrictModel):
    database_path: str = "/app/data/news.sqlite3"
    article_retention_days: int = Field(default=90, ge=1, le=3650)
    edition_retention_days: int | None = Field(default=None, ge=1, le=36500)
    backup_dir: str = "/app/data/backups"
    backup_retention: int = Field(default=7, ge=1, le=90)
    busy_timeout_ms: int = Field(default=5000, ge=100, le=60000)
    lock_timeout_seconds: int = Field(default=30, ge=0, le=600)


class TranslationSection(_StrictModel):
    provider: Literal["none"] = "none"
    target_language: Literal["en"] = "en"


class Settings(_StrictModel):
    app: AppSection = Field(default_factory=AppSection)
    scheduler: SchedulerSection = Field(default_factory=SchedulerSection)
    publication: PublicationSection = Field(default_factory=PublicationSection)
    collection: CollectionSection = Field(default_factory=CollectionSection)
    storage: StorageSection = Field(default_factory=StorageSection)
    translation: TranslationSection = Field(default_factory=TranslationSection)
    logging: LoggingSection = Field(default_factory=LoggingSection)


class SourceVerification(_StrictModel):
    status: Literal["verified", "failed", "unverified"] = "unverified"
    checked_at: str | None = None
    http_status: int | None = Field(default=None, ge=100, le=599)
    entry_count: int | None = Field(default=None, ge=0)
    notes: str | None = None


class SourceConfig(_StrictModel):
    id: str = Field(pattern=_ID_PATTERN)
    name: str = Field(min_length=1, max_length=120)
    url: str = Field(min_length=8, max_length=2048)
    homepage: str | None = Field(default=None, max_length=2048)
    categories: tuple[str, ...] = Field(min_length=1)
    language: str = Field(default="en", pattern=r"^[a-z]{2}(?:-[A-Z]{2})?$")
    type: Literal["journalism", "institution", "research", "aggregator", "vendor", "blog"] = (
        "journalism"
    )
    weight: float = Field(default=0.7, ge=0.0, le=1.0)
    enabled: bool = True
    verification: SourceVerification = Field(default_factory=SourceVerification)

    @field_validator("url", "homepage")
    @classmethod
    def _http_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not value.startswith(("https://", "http://")):
            raise ValueError(f"expected an absolute http(s) URL, got {value!r}")
        return value


class CategoryKeywords(_StrictModel):
    positive: tuple[str, ...] = ()
    negative: tuple[str, ...] = ()


class CategoryConfig(_StrictModel):
    id: str = Field(pattern=_ID_PATTERN)
    name: str = Field(min_length=1, max_length=80)
    order: int = Field(ge=0, le=99)
    enabled: bool = True
    color: str = Field(default="#5865F2", pattern=_COLOR_PATTERN)
    priority: float = Field(default=0.5, ge=0.0, le=1.0)
    max_articles: int | None = Field(default=None, ge=1, le=50)
    min_score: float | None = Field(default=None, ge=0.0, le=100.0)
    max_age_hours: float = Field(default=48.0, gt=0, le=24 * 30)
    half_life_hours: float = Field(default=24.0, gt=0, le=24 * 30)
    max_per_source: int | None = Field(default=None, ge=1, le=10)
    source_prior: float = Field(default=0.7, ge=0.0, le=1.0)
    description: str = Field(default="", max_length=200)
    keywords: CategoryKeywords = Field(default_factory=CategoryKeywords)
    source_only: bool = Field(default=False)

    @field_validator("keywords")
    @classmethod
    def _non_empty_phrases(cls, value: CategoryKeywords) -> CategoryKeywords:
        for phrase in (*value.positive, *value.negative):
            if not phrase.strip():
                raise ValueError("keyword phrases must not be empty")
        return value


class InterestRule(_StrictModel):
    phrase: str = Field(min_length=2, max_length=80)
    weight: float = Field(ge=0.0, le=1.0)
    categories: tuple[str, ...] = ()
    language: str = Field(default="en", pattern=r"^[a-z]{2}(?:-[A-Z]{2})?$")


class InterestsConfig(_StrictModel):
    interests: tuple[InterestRule, ...] = ()
    exclusions: tuple[str, ...] = ()


class ScoreWeights(_StrictModel):
    relevance: float = Field(default=0.35, ge=0.0)
    freshness: float = Field(default=0.25, ge=0.0)
    source_quality: float = Field(default=0.15, ge=0.0)
    interest: float = Field(default=0.15, ge=0.0)
    novelty: float = Field(default=0.10, ge=0.0)

    @model_validator(mode="after")
    def _normalisable(self) -> ScoreWeights:
        values = self.as_dict().values()
        if any(not math.isfinite(value) or value < 0 for value in values):
            raise ValueError("score weights must be finite and non-negative")
        if sum(values) <= 0:
            raise ValueError("at least one score weight must be positive")
        return self

    def as_dict(self) -> dict[str, float]:
        return {
            "relevance": self.relevance,
            "freshness": self.freshness,
            "source_quality": self.source_quality,
            "interest": self.interest,
            "novelty": self.novelty,
        }

    def normalised(self) -> dict[str, float]:
        values = self.as_dict()
        total = sum(values.values())
        return {key: value / total for key, value in values.items()}


class Thresholds(_StrictModel):
    min_score: float = Field(default=55.0, ge=0.0, le=100.0)
    min_relevance: float = Field(default=0.25, ge=0.0, le=1.0)
    max_negative_matches: int = Field(default=1, ge=0, le=10)


class DedupeConfig(_StrictModel):
    fuzzy_title_threshold: float = Field(default=92.0, ge=50.0, le=100.0)
    cosine_threshold: float = Field(default=0.85, ge=0.5, le=1.0)
    window_hours: int = Field(default=72, ge=1, le=24 * 30)
    max_candidates: int = Field(default=400, ge=10, le=5000)
    title_weight: float = Field(default=0.65, ge=0.0, le=1.0)
    description_weight: float = Field(default=0.35, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _vector_weights(self) -> DedupeConfig:
        if self.title_weight + self.description_weight <= 0:
            raise ValueError("title_weight + description_weight must be positive")
        return self


class HistoryConfig(_StrictModel):
    suppression_days: int = Field(default=7, ge=0, le=60)


class SelectionConfig(_StrictModel):
    max_per_source_per_category: int = Field(default=2, ge=1, le=10)
    allow_diversity_fallback: bool = True
    category_tiebreak: Literal["priority", "order"] = "priority"


class RankingConfig(_StrictModel):
    weights: ScoreWeights = Field(default_factory=ScoreWeights)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    dedupe: DedupeConfig = Field(default_factory=DedupeConfig)
    history: HistoryConfig = Field(default_factory=HistoryConfig)
    selection: SelectionConfig = Field(default_factory=SelectionConfig)


@dataclass(frozen=True)
class Secrets:
    """Resolved credentials. Never serialised, never logged, never stored."""

    webhook_url: str | None = None
    test_webhook_url: str | None = None

    @property
    def has_production(self) -> bool:
        return self.webhook_url is not None

    @property
    def has_test(self) -> bool:
        return self.test_webhook_url is not None

    def __repr__(self) -> str:  # pragma: no cover - defensive
        return (
            "Secrets(webhook_url="
            + ("set" if self.has_production else "unset")
            + ", test_webhook_url="
            + ("set" if self.has_test else "unset")
            + ")"
        )


@dataclass(frozen=True)
class Configuration:
    settings: Settings
    sources: tuple[SourceConfig, ...]
    categories: tuple[CategoryConfig, ...]
    interests: InterestsConfig
    ranking: RankingConfig
    config_dir: Path
    version: str

    @property
    def timezone(self) -> ZoneInfo:
        return ZoneInfo(self.settings.app.timezone)

    def category_by_id(self) -> dict[str, CategoryConfig]:
        return {category.id: category for category in self.categories}

    def source_by_id(self) -> dict[str, SourceConfig]:
        return {source.id: source for source in self.sources}

    def enabled_sources(self) -> tuple[SourceConfig, ...]:
        return tuple(source for source in self.sources if source.enabled)

    def enabled_categories(self) -> tuple[CategoryConfig, ...]:
        return tuple(sorted((c for c in self.categories if c.enabled), key=lambda c: c.order))

    def sources_for_category(self, category_id: str) -> tuple[SourceConfig, ...]:
        return tuple(
            source for source in self.sources if source.enabled and category_id in source.categories
        )

    def effective_max_articles(self, category: CategoryConfig) -> int:
        return min(
            category.max_articles or self.settings.publication.max_articles_per_category,
            self.settings.publication.max_articles_per_category,
        )

    def effective_min_score(self, category: CategoryConfig) -> float:
        return (
            category.min_score
            if category.min_score is not None
            else self.ranking.thresholds.min_score
        )

    def effective_max_per_source(self, category: CategoryConfig) -> int:
        return category.max_per_source or self.ranking.selection.max_per_source_per_category


def default_config_dir(environ: Mapping[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    return Path(env.get("DI_CONFIG_DIR", "config")).expanduser()


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ConfigurationError(f"missing configuration file: {path}") from exc
    except OSError as exc:
        raise ConfigurationError(f"cannot read {path}: {exc.strerror}") from exc
    if _WEBHOOK_PATTERN.search(raw):
        raise ConfigurationError(
            f"{path} appears to contain a Discord webhook URL; secrets belong in the "
            "environment or a mounted secret file, never in tracked YAML"
        )
    try:
        data = yaml.safe_load(raw)
    except yaml.YAMLError as exc:
        raise ConfigurationError(f"{path} is not valid YAML: {exc}") from exc
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigurationError(f"{path} must contain a YAML mapping at the top level")
    return data


def _deep_merge(base: dict[str, Any], overlay: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overlay.items():
        existing = merged.get(key)
        if isinstance(existing, dict) and isinstance(value, Mapping):
            merged[key] = _deep_merge(existing, value)
        else:
            merged[key] = value
    return merged


def _parse_env_scalar(raw: str) -> Any:
    try:
        parsed = yaml.safe_load(raw)
    except yaml.YAMLError:
        return raw
    return parsed if parsed is not None else ""


def env_overrides(environ: Mapping[str, str]) -> dict[str, Any]:
    """Translate ``DI__SECTION__KEY`` variables into a nested mapping.

    Only the settings file is overridable this way; feed, category, interest and
    ranking lists are file-only by design, except that ranking may be overridden
    through the same mechanism because it is a nested mapping.
    """
    overrides: dict[str, Any] = {}
    for key, value in environ.items():
        if not key.startswith("DI__"):
            continue
        parts = [part.lower() for part in key[len("DI__") :].split("__") if part]
        if not parts:
            continue
        cursor = overrides
        for part in parts[:-1]:
            cursor = cursor.setdefault(part, {})
            if not isinstance(cursor, dict):
                raise ConfigurationError(f"environment override {key} conflicts with another key")
        cursor[parts[-1]] = _parse_env_scalar(value)
    database_path = environ.get("DI_DATABASE_PATH")
    if database_path:
        overrides = _deep_merge(overrides, {"storage": {"database_path": database_path}})
    return overrides


def _format_validation_error(exc: ValidationError, source: str) -> str:
    lines = [f"invalid configuration in {source}:"]
    for error in exc.errors():
        location = ".".join(str(part) for part in error["loc"]) or "<root>"
        lines.append(f"  - {location}: {error['msg']}")
    return "\n".join(lines)


def _fingerprint(payload: Mapping[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]


def load_config(
    config_dir: Path | None = None,
    *,
    environ: Mapping[str, str] | None = None,
) -> Configuration:
    """Load and validate the five configuration files plus environment overrides."""
    env = os.environ if environ is None else environ
    directory = Path(config_dir) if config_dir is not None else default_config_dir(env)
    directory = directory.expanduser()
    if not directory.is_dir():
        raise ConfigurationError(f"configuration directory does not exist: {directory}")

    settings_data = _read_yaml(directory / "settings.yaml")
    overrides = env_overrides(env)
    ranking_overrides = overrides.pop("ranking", None)
    if overrides:
        settings_data = _deep_merge(settings_data, overrides)

    feeds_data = _read_yaml(directory / "feeds.yaml")
    categories_data = _read_yaml(directory / "categories.yaml")
    interests_data = _read_yaml(directory / "interests.yaml")
    ranking_data = _read_yaml(directory / "ranking.yaml")
    if isinstance(ranking_overrides, Mapping):
        ranking_data = _deep_merge(ranking_data, ranking_overrides)
    elif ranking_overrides is not None:
        raise ConfigurationError("DI__RANKING__ overrides must use nested keys")

    try:
        settings = Settings.model_validate(settings_data)
    except ValidationError as exc:
        raise ConfigurationError(_format_validation_error(exc, "settings.yaml")) from exc

    try:
        sources = tuple(
            SourceConfig.model_validate(item)
            for item in _require_list(feeds_data, "sources", "feeds.yaml")
        )
    except ValidationError as exc:
        raise ConfigurationError(_format_validation_error(exc, "feeds.yaml")) from exc

    try:
        categories = tuple(
            CategoryConfig.model_validate(item)
            for item in _require_list(categories_data, "categories", "categories.yaml")
        )
    except ValidationError as exc:
        raise ConfigurationError(_format_validation_error(exc, "categories.yaml")) from exc

    try:
        interests = InterestsConfig.model_validate(interests_data)
    except ValidationError as exc:
        raise ConfigurationError(_format_validation_error(exc, "interests.yaml")) from exc

    try:
        ranking = RankingConfig.model_validate(ranking_data)
    except ValidationError as exc:
        raise ConfigurationError(_format_validation_error(exc, "ranking.yaml")) from exc

    _cross_validate(settings, sources, categories, interests)

    fingerprint = _fingerprint(
        {
            "settings": settings.model_dump(mode="json"),
            "sources": [
                source.model_dump(mode="json", exclude={"verification"}) for source in sources
            ],
            "categories": [category.model_dump(mode="json") for category in categories],
            "interests": interests.model_dump(mode="json"),
            "ranking": ranking.model_dump(mode="json"),
        }
    )

    return Configuration(
        settings=settings,
        sources=sources,
        categories=categories,
        interests=interests,
        ranking=ranking,
        config_dir=directory,
        version=fingerprint,
    )


def _require_list(data: Mapping[str, Any], key: str, filename: str) -> list[Any]:
    value = data.get(key)
    if not isinstance(value, list) or not value:
        raise ConfigurationError(f"{filename} must define a non-empty '{key}:' list")
    return value


def _cross_validate(
    settings: Settings,
    sources: tuple[SourceConfig, ...],
    categories: tuple[CategoryConfig, ...],
    interests: InterestsConfig,
) -> None:
    category_ids = [category.id for category in categories]
    if len(set(category_ids)) != len(category_ids):
        raise ConfigurationError("categories.yaml contains duplicate category ids")
    orders = [category.order for category in categories]
    if len(set(orders)) != len(orders):
        raise ConfigurationError("categories.yaml contains duplicate order values")

    source_ids = [source.id for source in sources]
    if len(set(source_ids)) != len(source_ids):
        raise ConfigurationError("feeds.yaml contains duplicate source ids")

    known_categories = set(category_ids)
    for source in sources:
        unknown = sorted(set(source.categories) - known_categories)
        if unknown:
            raise ConfigurationError(
                f"feeds.yaml source {source.id!r} references unknown categories: "
                + ", ".join(unknown)
            )
        if len(set(source.categories)) != len(source.categories):
            raise ConfigurationError(f"feeds.yaml source {source.id!r} repeats a category")

    for rule in interests.interests:
        unknown = sorted(set(rule.categories) - known_categories)
        if unknown:
            raise ConfigurationError(
                f"interests.yaml phrase {rule.phrase!r} references unknown categories: "
                + ", ".join(unknown)
            )

    if not any(category.enabled for category in categories):
        raise ConfigurationError("categories.yaml disables every category; nothing to publish")
    if not any(source.enabled for source in sources):
        raise ConfigurationError("feeds.yaml disables every source; nothing to collect")

    global_max = settings.publication.max_articles_per_category
    for category in categories:
        if category.max_articles is not None and category.max_articles > global_max:
            raise ConfigurationError(
                f"categories.yaml category {category.id!r} sets max_articles="
                f"{category.max_articles}, above publication.max_articles_per_category="
                f"{global_max}"
            )
        if category.enabled and not any(
            category.id in source.categories and source.enabled for source in sources
        ):
            raise ConfigurationError(
                f"categories.yaml category {category.id!r} is enabled but no enabled source "
                "feeds it; disable the category or add a source"
            )


def _secret_from(
    environ: Mapping[str, str], env_name: str, file_name: str | None, label: str
) -> str | None:
    from_env = environ.get(env_name, "").strip()
    from_file: str | None = None
    if file_name:
        path = Path(file_name).expanduser()
        try:
            from_file = path.read_text(encoding="utf-8").strip()
        except FileNotFoundError as exc:
            raise ConfigurationError(f"{label} secret file does not exist: {path}") from exc
        except OSError as exc:
            raise ConfigurationError(
                f"cannot read {label} secret file {path}: {exc.strerror}"
            ) from exc
        if not from_file:
            raise ConfigurationError(f"{label} secret file {path} is empty")
    if from_env and from_file and from_env != from_file:
        raise ConfigurationError(
            f"{label} is set both in {env_name} and in {file_name} with different values; "
            "keep exactly one source of truth"
        )
    return from_env or from_file


def _validate_webhook(url: str, label: str) -> str:
    if not _WEBHOOK_PATTERN.fullmatch(url):
        raise ConfigurationError(
            f"{label} does not look like a Discord webhook URL "
            "(expected https://discord.com/api/webhooks/<id>/<token>); "
            "check for a copy-paste error, and never commit it"
        )
    return url


def resolve_secrets(config: Configuration, *, environ: Mapping[str, str] | None = None) -> Secrets:
    """Read webhook URLs from the environment or mounted files."""
    env = os.environ if environ is None else environ
    discord = config.settings.publication.discord
    production = _secret_from(env, discord.webhook_env, discord.webhook_file, "production webhook")
    test = _secret_from(env, discord.test_webhook_env, discord.test_webhook_file, "test webhook")
    if production:
        production = _validate_webhook(production, "DISCORD_WEBHOOK_URL")
    if test:
        test = _validate_webhook(test, "DISCORD_TEST_WEBHOOK_URL")
    if production and test and production == test:
        raise ConfigurationError(
            "the test and production webhook URLs are identical; use a separate test channel"
        )
    return Secrets(webhook_url=production, test_webhook_url=test)


def validate_publication_ready(config: Configuration, secrets: Secrets) -> None:
    """Raise unless automatic publication is armed and configured safely."""
    if not config.settings.publication.enabled:
        raise ConfigurationError(
            "publication is disabled; set publication.enabled: true "
            "(or DI__PUBLICATION__ENABLED=true) once previews look correct"
        )
    if config.settings.publication.destination == "discord" and not secrets.has_production:
        raise ConfigurationError(
            "publication is enabled but no production webhook is configured; set "
            f"{config.settings.publication.discord.webhook_env} or a mounted secret file"
        )


def require_test_webhook(config: Configuration, secrets: Secrets) -> str:
    url = secrets.test_webhook_url
    if url is None:
        raise ConfigurationError(
            "no test webhook configured; set "
            f"{config.settings.publication.discord.test_webhook_env} to a separate test channel"
        )
    return url


def describe_config_sources(config: Configuration) -> Iterable[str]:
    return (str(config.config_dir / name) for name in DEFAULT_CONFIG_FILES)


__all__ = [
    "AppSection",
    "CategoryConfig",
    "CollectionSection",
    "Configuration",
    "DedupeConfig",
    "DiscordSection",
    "HistoryConfig",
    "InterestRule",
    "InterestsConfig",
    "LoggingSection",
    "PublicationSection",
    "RankingConfig",
    "SchedulerSection",
    "ScoreWeights",
    "Secrets",
    "SelectionConfig",
    "Settings",
    "SourceConfig",
    "StorageSection",
    "Thresholds",
    "TranslationSection",
    "default_config_dir",
    "env_overrides",
    "load_config",
    "require_test_webhook",
    "resolve_secrets",
    "validate_publication_ready",
]
