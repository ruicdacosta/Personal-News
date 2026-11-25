"""Shared test fixtures.

All tests are offline: no real sockets, no real Discord, no production database.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml

from daily_intelligence.utils.clock import FrozenClock

REPO_ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = REPO_ROOT / "config"
FIXTURES_DIR = Path(__file__).parent / "fixtures"

FAKE_PRODUCTION_WEBHOOK = (
    "https://discord.com/api/webhooks/123456789012345678/fake-production-token-abcdefghijklmnop"
)
FAKE_TEST_WEBHOOK = (
    "https://discord.com/api/webhooks/987654321098765432/fake-test-token-abcdefghijklmnopqrst"
)


@pytest.fixture
def frozen_clock() -> FrozenClock:
    return FrozenClock(datetime(2026, 11, 25, 7, 0, tzinfo=UTC))


@pytest.fixture
def config_dir(tmp_path: Path) -> Path:
    """A private copy of the repository configuration."""
    target = tmp_path / "config"
    shutil.copytree(CONFIG_DIR, target)
    return target


@pytest.fixture
def mutate_config(config_dir: Path) -> Callable[[str, Callable[[dict], None]], None]:
    """Edit one YAML file in the copied configuration directory."""

    def _mutate(filename: str, mutator: Callable[[dict], None]) -> None:
        path = config_dir / filename
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        mutator(data)
        path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")

    return _mutate


@pytest.fixture
def empty_database(tmp_path: Path) -> Path:
    return tmp_path / "data" / "news.sqlite3"
