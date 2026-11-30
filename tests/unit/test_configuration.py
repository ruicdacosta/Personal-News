"""Configuration loading and validation tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from daily_intelligence.configuration import (
    load_config,
    resolve_secrets,
    validate_publication_ready,
)
from daily_intelligence.errors import ConfigurationError
from tests.conftest import FAKE_PRODUCTION_WEBHOOK, FAKE_TEST_WEBHOOK


def test_repository_configuration_is_valid(config_dir: Path) -> None:
    config = load_config(config_dir, environ={})
    assert config.settings.app.timezone == "Europe/Lisbon"
    assert len(config.categories) == 9
    assert len(config.sources) >= 20
    assert len(config.enabled_categories()) == 9
    assert len(config.version) == 12
    assert config.settings.publication.enabled is False


def test_every_category_has_at_least_one_source(config_dir: Path) -> None:
    config = load_config(config_dir, environ={})
    for category in config.enabled_categories():
        assert config.sources_for_category(category.id), category.id


def test_shipped_category_caps_are_even(config_dir: Path) -> None:
    """Even caps keep every theme on whole two-tile rows in the digest."""
    config = load_config(config_dir, environ={})
    expected = {
        "international": 2,
        "portugal": 4,
        "politics": 2,
        "ai": 2,
        "robotics": 4,
        "energy": 2,
        "scientific": 2,
        "football": 2,
        "video_picks": 2,
    }
    caps = {category.id: category.max_articles for category in config.enabled_categories()}
    assert caps == expected
    assert all(cap % 2 == 0 for cap in caps.values())
    assert config.settings.publication.max_articles_per_category % 2 == 0
    # The lower floor keeps enough eligible stories to fill the even caps.
    assert config.ranking.thresholds.min_score == 40


def test_config_version_changes_with_content(config_dir: Path, mutate_config: object) -> None:
    before = load_config(config_dir, environ={}).version
    mutate = mutate_config  # type: ignore[assignment]
    mutate("settings.yaml", lambda data: data["app"].__setitem__("name", "Other"))  # type: ignore[operator]
    after = load_config(config_dir, environ={}).version
    assert before != after


def test_unknown_setting_key_is_rejected(config_dir: Path, mutate_config: object) -> None:
    mutate_config("settings.yaml", lambda data: data.__setitem__("surprise", 1))  # type: ignore[operator]
    with pytest.raises(ConfigurationError, match="surprise"):
        load_config(config_dir, environ={})


def test_invalid_timezone_is_rejected(config_dir: Path, mutate_config: object) -> None:
    mutate_config(
        "settings.yaml",
        lambda data: data["app"].__setitem__("timezone", "Mars/Olympus_Mons"),  # type: ignore[index]
    )
    with pytest.raises(ConfigurationError, match="timezone"):
        load_config(config_dir, environ={})


def test_interval_must_divide_the_day_in_wall_clock_mode(
    config_dir: Path, mutate_config: object
) -> None:
    mutate_config(
        "settings.yaml",
        lambda data: data["scheduler"].__setitem__("collection_interval_minutes", 100),  # type: ignore[index]
    )
    with pytest.raises(ConfigurationError, match="does not divide"):
        load_config(config_dir, environ={})


def test_discord_cleanup_must_follow_publication(config_dir: Path, mutate_config: object) -> None:
    mutate_config(
        "settings.yaml",
        lambda data: data["scheduler"].__setitem__("discord_cleanup_time", "06:59"),  # type: ignore[index]
    )
    with pytest.raises(ConfigurationError, match="discord_cleanup_time"):
        load_config(config_dir, environ={})


def test_discord_cleanup_must_precede_recovery_deadline(
    config_dir: Path, mutate_config: object
) -> None:
    mutate_config(
        "settings.yaml",
        lambda data: data["scheduler"].__setitem__("discord_cleanup_time", "12:01"),  # type: ignore[index]
    )
    with pytest.raises(ConfigurationError, match="discord_cleanup_time"):
        load_config(config_dir, environ={})


def test_elapsed_mode_allows_any_interval(config_dir: Path, mutate_config: object) -> None:
    def _change(data: dict) -> None:
        data["scheduler"]["collection_interval_minutes"] = 100
        data["scheduler"]["collection_mode"] = "elapsed"

    mutate_config("settings.yaml", _change)
    config = load_config(config_dir, environ={})
    assert config.settings.scheduler.collection_interval_minutes == 100


def test_duplicate_source_ids_are_rejected(config_dir: Path, mutate_config: object) -> None:
    def _duplicate(data: dict) -> None:
        data["sources"].append(dict(data["sources"][0]))

    mutate_config("feeds.yaml", _duplicate)
    with pytest.raises(ConfigurationError, match="duplicate source ids"):
        load_config(config_dir, environ={})


def test_source_with_unknown_category_is_rejected(config_dir: Path, mutate_config: object) -> None:
    mutate_config(
        "feeds.yaml",
        lambda data: data["sources"][0].__setitem__("categories", ["nope"]),  # type: ignore[index]
    )
    with pytest.raises(ConfigurationError, match="unknown categories"):
        load_config(config_dir, environ={})


def test_enabled_category_without_source_is_rejected(
    config_dir: Path, mutate_config: object
) -> None:
    def _drop_football_sources(data: dict) -> None:
        for source in data["sources"]:
            if source["categories"] == ["football"]:
                source["enabled"] = False

    mutate_config("feeds.yaml", _drop_football_sources)
    with pytest.raises(ConfigurationError, match="no enabled source"):
        load_config(config_dir, environ={})


def test_zero_weights_are_rejected(config_dir: Path, mutate_config: object) -> None:
    mutate_config(
        "ranking.yaml",
        lambda data: data["weights"].update(
            {"relevance": 0, "freshness": 0, "source_quality": 0, "interest": 0, "novelty": 0}
        ),
    )
    with pytest.raises(ConfigurationError, match="at least one score weight"):
        load_config(config_dir, environ={})


def test_category_cap_above_global_cap_is_rejected(config_dir: Path, mutate_config: object) -> None:
    mutate_config(
        "categories.yaml",
        lambda data: data["categories"][0].__setitem__("max_articles", 10),  # type: ignore[index]
    )
    with pytest.raises(ConfigurationError, match="max_articles"):
        load_config(config_dir, environ={})


def test_webhook_url_in_yaml_is_rejected(config_dir: Path) -> None:
    path = config_dir / "settings.yaml"
    path.write_text(
        path.read_text(encoding="utf-8") + f"\n# leaked: {FAKE_PRODUCTION_WEBHOOK}\n",
        encoding="utf-8",
    )
    with pytest.raises(ConfigurationError, match="webhook URL"):
        load_config(config_dir, environ={})


def test_environment_overrides_are_typed(config_dir: Path) -> None:
    config = load_config(
        config_dir,
        environ={
            "DI__PUBLICATION__ENABLED": "true",
            "DI__SCHEDULER__COLLECTION_INTERVAL_MINUTES": "120",
            "DI_DATABASE_PATH": "/srv/daily-intelligence/news.sqlite3",
        },
    )
    assert config.settings.publication.enabled is True
    assert config.settings.scheduler.collection_interval_minutes == 120
    assert config.settings.storage.database_path == "/srv/daily-intelligence/news.sqlite3"


def test_ranking_can_be_overridden_by_environment(config_dir: Path) -> None:
    config = load_config(
        config_dir,
        environ={
            "DI__RANKING__THRESHOLDS__MIN_SCORE": "61",
            "DI__RANKING__HISTORY__SUPPRESSION_DAYS": "3",
        },
    )
    assert config.ranking.thresholds.min_score == 61
    assert config.ranking.history.suppression_days == 3


def test_armed_without_webhook_fails_validation(config_dir: Path) -> None:
    config = load_config(config_dir, environ={"DI__PUBLICATION__ENABLED": "true"})
    secrets = resolve_secrets(config, environ={})
    with pytest.raises(ConfigurationError, match="no production webhook"):
        validate_publication_ready(config, secrets)


def test_armed_with_webhook_is_ready(config_dir: Path) -> None:
    config = load_config(config_dir, environ={"DI__PUBLICATION__ENABLED": "true"})
    secrets = resolve_secrets(config, environ={"DISCORD_WEBHOOK_URL": FAKE_PRODUCTION_WEBHOOK})
    validate_publication_ready(config, secrets)


def test_secrets_reject_non_discord_url(config_dir: Path) -> None:
    config = load_config(config_dir, environ={})
    with pytest.raises(ConfigurationError, match="Discord webhook"):
        resolve_secrets(config, environ={"DISCORD_WEBHOOK_URL": "https://example.com/hook"})


def test_secrets_reject_identical_test_and_production(config_dir: Path) -> None:
    config = load_config(config_dir, environ={})
    with pytest.raises(ConfigurationError, match="identical"):
        resolve_secrets(
            config,
            environ={
                "DISCORD_WEBHOOK_URL": FAKE_PRODUCTION_WEBHOOK,
                "DISCORD_TEST_WEBHOOK_URL": FAKE_PRODUCTION_WEBHOOK,
            },
        )


def test_secret_file_is_supported(config_dir: Path, tmp_path: Path) -> None:
    secret = tmp_path / "webhook"
    secret.write_text(FAKE_PRODUCTION_WEBHOOK + "\n", encoding="utf-8")

    def _set_file(data: dict) -> None:
        data["publication"]["discord"]["webhook_file"] = str(secret)

    import yaml

    settings = yaml.safe_load((config_dir / "settings.yaml").read_text(encoding="utf-8"))
    _set_file(settings)
    (config_dir / "settings.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")

    config = load_config(config_dir, environ={})
    secrets = resolve_secrets(config, environ={})
    assert secrets.webhook_url == FAKE_PRODUCTION_WEBHOOK


def test_conflicting_secret_sources_are_rejected(config_dir: Path, tmp_path: Path) -> None:
    secret = tmp_path / "webhook"
    secret.write_text(FAKE_TEST_WEBHOOK, encoding="utf-8")

    import yaml

    settings = yaml.safe_load((config_dir / "settings.yaml").read_text(encoding="utf-8"))
    settings["publication"]["discord"]["webhook_file"] = str(secret)
    (config_dir / "settings.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")

    config = load_config(config_dir, environ={})
    with pytest.raises(ConfigurationError, match="different values"):
        resolve_secrets(config, environ={"DISCORD_WEBHOOK_URL": FAKE_PRODUCTION_WEBHOOK})


def test_secrets_repr_does_not_leak(config_dir: Path) -> None:
    config = load_config(config_dir, environ={})
    secrets = resolve_secrets(config, environ={"DISCORD_WEBHOOK_URL": FAKE_PRODUCTION_WEBHOOK})
    assert FAKE_PRODUCTION_WEBHOOK not in repr(secrets)
    assert "set" in repr(secrets)
