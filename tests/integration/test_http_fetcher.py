"""HTTP fetching against a mocked transport.

No test in this module opens a socket: every request goes through
``httpx.MockTransport`` and every DNS answer comes from an injected resolver.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

import httpx
import pytest

from daily_intelligence.collectors.http import FetchPolicy, HttpFetcher
from daily_intelligence.errors import FetchError, UnsafeURLError
from daily_intelligence.utils.clock import FrozenClock

PUBLIC_IP = "93.184.216.34"


def _policy(**overrides: object) -> FetchPolicy:
    values: dict[str, object] = {
        "max_retries": 2,
        "retry_base_seconds": 0.01,
        "max_response_bytes": 4096,
        "max_redirects": 2,
    }
    values.update(overrides)
    return FetchPolicy(**values)  # type: ignore[arg-type]


def _fetcher(
    handler: object,
    *,
    resolver: object = None,
    sleep: object = None,
    policy: FetchPolicy | None = None,
    clock: FrozenClock | None = None,
) -> tuple[HttpFetcher, list[float]]:
    sleeps: list[float] = []

    def _sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = httpx.Client(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]
    fetcher = HttpFetcher(
        policy or _policy(),
        client=client,
        resolver=resolver or (lambda host, port: (PUBLIC_IP,)),  # type: ignore[arg-type]
        sleep=_sleep if sleep is None else sleep,  # type: ignore[arg-type]
        clock=clock or FrozenClock(datetime(2026, 11, 25, 7, 0, tzinfo=UTC)),
    )
    return fetcher, sleeps


def test_successful_fetch_is_pinned_to_a_validated_address() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            content=b"<rss version='2.0'/>",
            headers={"etag": '"v1"', "last-modified": "Wed, 25 Nov 2026 06:00:00 GMT"},
        )

    fetcher, _ = _fetcher(handler)
    result = fetcher.fetch("https://example.com/feed?x=1")

    assert result.status_code == 200
    assert result.content == b"<rss version='2.0'/>"
    assert result.etag == '"v1"'
    assert result.last_modified == "Wed, 25 Nov 2026 06:00:00 GMT"
    assert result.not_modified is False
    assert result.attempts == 1
    assert len(seen) == 1
    request = seen[0]
    assert request.url.host == PUBLIC_IP
    assert request.url.path == "/feed"
    assert request.url.query == b"x=1"
    assert request.headers["host"] == "example.com"
    fetcher.close()


def test_conditional_headers_are_sent() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(304)

    fetcher, _ = _fetcher(handler)
    result = fetcher.fetch(
        "https://example.com/feed",
        etag='"v1"',
        last_modified="Wed, 25 Nov 2026 06:00:00 GMT",
    )
    assert result.not_modified is True
    assert result.content is None
    assert seen[0].headers["if-none-match"] == '"v1"'
    assert seen[0].headers["if-modified-since"] == "Wed, 25 Nov 2026 06:00:00 GMT"


def test_redirects_are_followed_manually() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path == "/old":
            return httpx.Response(302, headers={"location": "https://example.com/new"})
        return httpx.Response(200, content=b"final")

    fetcher, _ = _fetcher(handler)
    result = fetcher.fetch("https://example.com/old")
    assert result.content == b"final"
    assert result.url == "https://example.com/new"
    assert seen == ["/old", "/new"]


def test_redirect_to_plain_http_is_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(301, headers={"location": "http://example.com/new"})

    fetcher, _ = _fetcher(handler)
    with pytest.raises(UnsafeURLError, match="plain HTTP"):
        fetcher.fetch("https://example.com/old")


def test_redirect_without_location_is_an_error() -> None:
    fetcher, _ = _fetcher(lambda request: httpx.Response(302))
    with pytest.raises(FetchError, match="without a Location"):
        fetcher.fetch("https://example.com/old")


def test_redirect_limit_is_enforced() -> None:
    fetcher, _ = _fetcher(
        lambda request: httpx.Response(302, headers={"location": "https://example.com/again"}),
        policy=_policy(max_redirects=1),
    )
    with pytest.raises(FetchError, match="too many redirects"):
        fetcher.fetch("https://example.com/old")


def test_404_is_terminal_and_not_retried() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(404)

    fetcher, _ = _fetcher(handler)
    with pytest.raises(FetchError) as excinfo:
        fetcher.fetch("https://example.com/feed")
    assert excinfo.value.status_code == 404
    assert excinfo.value.retryable is False
    assert len(calls) == 1


def test_5xx_is_retried_then_succeeds() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(200, content=b"ok")

    fetcher, sleeps = _fetcher(handler)
    result = fetcher.fetch("https://example.com/feed")
    assert result.content == b"ok"
    assert result.attempts == 2
    assert len(calls) == 2
    assert len(sleeps) == 1


def test_retry_after_seconds_is_honoured() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "7"})
        return httpx.Response(200, content=b"ok")

    fetcher, sleeps = _fetcher(handler)
    fetcher.fetch("https://example.com/feed")
    assert sleeps == [7.0]


def test_retry_after_date_is_honoured() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "Wed, 25 Nov 2026 07:00:05 GMT"})
        return httpx.Response(200, content=b"ok")

    fetcher, sleeps = _fetcher(handler)
    fetcher.fetch("https://example.com/feed")
    assert sleeps == [5.0]


def test_retry_after_is_clamped() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "9999"})
        return httpx.Response(200, content=b"ok")

    fetcher, sleeps = _fetcher(handler, policy=_policy(max_retry_after_seconds=30))
    fetcher.fetch("https://example.com/feed")
    assert sleeps == [30.0]


def test_timeout_is_retried_and_then_reported() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        raise httpx.ReadTimeout("slow server", request=request)

    fetcher, sleeps = _fetcher(handler, policy=_policy(max_retries=1))
    with pytest.raises(FetchError, match="after 2 attempt"):
        fetcher.fetch("https://example.com/feed")
    assert len(calls) == 2
    assert len(sleeps) == 1


def test_retry_stops_before_the_cycle_deadline() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(503)

    fetcher, _ = _fetcher(handler, policy=_policy(max_retries=5))
    with pytest.raises(FetchError):
        fetcher.fetch("https://example.com/feed", deadline_monotonic=time.monotonic())
    assert len(calls) == 1


def test_falls_back_to_the_next_resolved_address() -> None:
    def resolver(host: str, port: int) -> tuple[str, ...]:
        return ("203.0.113.10", PUBLIC_IP)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "203.0.113.10":
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, content=b"ok")

    fetcher, _ = _fetcher(handler, resolver=resolver)
    result = fetcher.fetch("https://example.com/feed")
    assert result.content == b"ok"
    assert result.attempts == 1


def test_private_literal_is_rejected_before_any_request() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, content=b"should not happen")

    fetcher, _ = _fetcher(handler, policy=_policy(allow_http=True))
    with pytest.raises(UnsafeURLError):
        fetcher.fetch("http://127.0.0.1/feed")
    assert calls == []


def test_rebinding_resolver_failure_prevents_the_request() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200)

    def resolver(host: str, port: int) -> tuple[str, ...]:
        raise UnsafeURLError("resolved to a private address")

    fetcher, _ = _fetcher(handler, resolver=resolver)
    with pytest.raises(UnsafeURLError):
        fetcher.fetch("https://example.com/feed")
    assert calls == []


def test_declared_oversize_response_is_rejected() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"x" * 20,
            headers={"content-length": "20"},
        )

    fetcher, _ = _fetcher(handler, policy=_policy(max_response_bytes=10))
    with pytest.raises(FetchError, match="above the"):
        fetcher.fetch("https://example.com/feed")


def test_streamed_oversize_response_is_rejected_after_decompression() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=b"x" * 20,
            headers={"content-length": "5"},
        )

    fetcher, _ = _fetcher(handler, policy=_policy(max_response_bytes=10))
    with pytest.raises(FetchError, match="exceeded the"):
        fetcher.fetch("https://example.com/feed")


def test_injected_client_is_not_closed_by_the_fetcher() -> None:
    client = httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200)))
    fetcher = HttpFetcher(_policy(), client=client)
    fetcher.close()
    assert not client.is_closed
    client.close()
