"""Exception hierarchy.

Every error the application raises deliberately derives from
:class:`DailyIntelligenceError`, so the CLI can map failures onto exit codes
without inspecting message text.
"""

from __future__ import annotations


class DailyIntelligenceError(Exception):
    """Base class for all deliberate application errors."""

    exit_code = 1


class ConfigurationError(DailyIntelligenceError):
    """Configuration is missing, malformed or internally inconsistent."""

    exit_code = 2


class FeedError(DailyIntelligenceError):
    """A feed could not be fetched or parsed."""


class FetchError(FeedError):
    """Transport-level failure while fetching a feed.

    ``retryable`` distinguishes a transient condition (timeout, 5xx, 429) from a
    terminal one (404, malformed URL). ``retry_after_seconds`` carries an explicit
    server request to wait. ``status_code`` is set when the server answered with a
    non-success status, so source health can record it.
    """

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        retry_after_seconds: float | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.retry_after_seconds = retry_after_seconds
        self.status_code = status_code


class RetryableFetchError(FetchError):
    """A failure that may succeed if retried later."""

    def __init__(
        self,
        message: str,
        *,
        retry_after_seconds: float | None = None,
        status_code: int | None = None,
    ) -> None:
        super().__init__(
            message,
            retryable=True,
            retry_after_seconds=retry_after_seconds,
            status_code=status_code,
        )


class UnsafeURLError(FetchError):
    """A URL was rejected by the egress safety policy."""


class ParseError(FeedError):
    """A feed payload was not usable RSS/Atom."""


class StorageError(DailyIntelligenceError):
    """Database or filesystem state could not be read or written."""


class LockError(StorageError):
    """Another process holds the application lock."""


class DeliveryError(DailyIntelligenceError):
    """A delivery attempt failed in a way that is safe to retry."""


class AmbiguousDeliveryError(DeliveryError):
    """A delivery may or may not have reached Discord; never auto-resend."""


class OperatorError(DailyIntelligenceError):
    """The requested operation needs an explicit operator decision."""

    exit_code = 3


class HealthCheckError(DailyIntelligenceError):
    """The local healthcheck found a condition that needs attention."""

    exit_code = 4
