"""Structured logging with redaction.

Two formats are supported: compact human-readable text for a terminal, and
one-object-per-line JSON for Docker log collection. Both pass every rendered
message through :func:`daily_intelligence.utils.redact.redact`.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from datetime import UTC, datetime
from typing import Any

from daily_intelligence.utils.redact import redact

_CONFIGURED = False

_RESERVED = frozenset(
    {
        "args",
        "asctime",
        "created",
        "exc_info",
        "exc_text",
        "filename",
        "funcName",
        "levelname",
        "levelno",
        "lineno",
        "module",
        "msecs",
        "message",
        "msg",
        "name",
        "pathname",
        "process",
        "processName",
        "relativeCreated",
        "stack_info",
        "taskName",
        "thread",
        "threadName",
    }
)


class _RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(record.getMessage())
        record.args = ()
        if record.exc_info and record.exc_info[1] is not None:
            record.exc_text = redact(str(record.exc_info[1]))
        return True


class JsonFormatter(logging.Formatter):
    """One JSON object per line, safe for Docker's json-file driver."""

    def __init__(self, *, version: str, build_sha: str | None = None) -> None:
        super().__init__()
        self._version = version
        self._build_sha = build_sha

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC)
            .isoformat(timespec="milliseconds")
            .replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": redact(record.getMessage()),
            "version": self._version,
        }
        if self._build_sha:
            payload["build"] = self._build_sha
        for key, value in record.__dict__.items():
            if key not in _RESERVED and not key.startswith("_"):
                payload[key] = redact(value) if isinstance(value, str) else value
        if record.exc_info:
            payload["exception"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, ensure_ascii=False, default=str)


class TextFormatter(logging.Formatter):
    """Readable single-line output for interactive use."""

    def format(self, record: logging.LogRecord) -> str:
        stamp = datetime.fromtimestamp(record.created, tz=UTC).strftime("%H:%M:%S")
        extras = {
            key: value
            for key, value in record.__dict__.items()
            if key not in _RESERVED and not key.startswith("_")
        }
        suffix = " " + " ".join(f"{key}={value}" for key, value in sorted(extras.items()))
        return f"{stamp} {record.levelname:<7} {record.name}: {redact(record.getMessage())}{suffix}"


def configure_logging(
    level: str = "INFO",
    fmt: str = "json",
    *,
    version: str = "0.1.0",
    stream: Any | None = None,
) -> None:
    """Configure the root logger once per process."""
    global _CONFIGURED
    handler = logging.StreamHandler(stream or sys.stdout)
    if fmt == "json":
        handler.setFormatter(
            JsonFormatter(version=version, build_sha=os.environ.get("DI_BUILD_SHA"))
        )
    else:
        handler.setFormatter(TextFormatter())
    handler.addFilter(_RedactionFilter())

    root = logging.getLogger()
    for existing in list(root.handlers):
        root.removeHandler(existing)
    root.addHandler(handler)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))

    # Third-party loggers are noisy at DEBUG and may include request URLs.
    for noisy in ("httpx", "httpcore", "apscheduler.executors.default"):
        logging.getLogger(noisy).setLevel(max(logging.WARNING, root.level))
    _CONFIGURED = True


def is_configured() -> bool:
    return _CONFIGURED
