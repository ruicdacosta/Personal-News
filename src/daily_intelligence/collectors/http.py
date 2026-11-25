"""Bounded, SSRF-resistant HTTP fetching for feeds.

Design notes:

* Redirects are followed manually so that every hop is validated and pinned.
* The request is sent to a validated IP literal with the original ``Host`` header
  and TLS SNI, which closes the DNS-rebinding window.
* Responses are streamed with a hard cap on decompressed size.
* Retries are bounded, jittered and deadline-aware, and honour ``Retry-After``.
"""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from daily_intelligence.errors import FetchError, RetryableFetchError, UnsafeURLError
from daily_intelligence.utils.clock import Clock, SystemClock
from daily_intelligence.utils.netguard import (
    host_header,
    pinned_url,
    resolve_public_addresses,
    validate_url,
)

REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
RETRYABLE_STATUSES = frozenset({429, 500, 502, 503, 504})

Resolver = Callable[[str, int], tuple[str, ...]]


@dataclass(frozen=True)
class FetchPolicy:
    allow_http: bool = False
    connect_timeout_seconds: float = 10.0
    request_timeout_seconds: float = 20.0
    max_response_bytes: int = 5 * 1024 * 1024
    max_redirects: int = 5
    max_retries: int = 3
    retry_base_seconds: float = 1.0
    max_retry_after_seconds: int = 120
    user_agent: str = "DailyIntelligence/0.1"


@dataclass(frozen=True)
class FetchResult:
    url: str
    status_code: int
    content: bytes | None
    etag: str | None
    last_modified: str | None
    not_modified: bool
    attempts: int
    elapsed_seconds: float
    location: str | None = None


class HttpFetcher:
    def __init__(
        self,
        policy: FetchPolicy,
        *,
        client: httpx.Client | None = None,
        resolver: Resolver = resolve_public_addresses,
        sleep: Callable[[float], None] = time.sleep,
        clock: Clock | None = None,
    ) -> None:
        self.policy = policy
        self._client = client
        self._resolver = resolver
        self._sleep = sleep
        self._clock: Clock = clock or SystemClock()
        self._owns_client = client is None
        self._client_lock = threading.Lock()

    # -- lifecycle ----------------------------------------------------------

    def client(self) -> httpx.Client:
        if self._client is not None:
            return self._client
        with self._client_lock:
            if self._client is None:
                self._client = httpx.Client(
                    timeout=httpx.Timeout(
                        self.policy.request_timeout_seconds,
                        connect=self.policy.connect_timeout_seconds,
                    ),
                    follow_redirects=False,
                    verify=True,
                    trust_env=False,
                    limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
                    headers={
                        "User-Agent": self.policy.user_agent,
                        "Accept": (
                            "application/rss+xml, application/atom+xml, application/rdf+xml, "
                            "application/xml;q=0.9, text/xml;q=0.8, */*;q=0.1"
                        ),
                    },
                )
            return self._client

    def close(self) -> None:
        if self._client is not None and self._owns_client:
            self._client.close()
            self._client = None

    def __enter__(self) -> HttpFetcher:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # -- public API ---------------------------------------------------------

    def fetch(
        self,
        url: str,
        *,
        etag: str | None = None,
        last_modified: str | None = None,
        deadline_monotonic: float | None = None,
    ) -> FetchResult:
        """Fetch ``url`` with conditional headers, returning the final response."""
        attempts = 0
        started = time.monotonic()
        last_error: FetchError | None = None
        for attempt in range(self.policy.max_retries + 1):
            attempts += 1
            try:
                result = self._attempt(url, etag=etag, last_modified=last_modified)
                return FetchResult(
                    url=result.url,
                    status_code=result.status_code,
                    content=result.content,
                    etag=result.etag,
                    last_modified=result.last_modified,
                    not_modified=result.not_modified,
                    attempts=attempts,
                    elapsed_seconds=round(time.monotonic() - started, 3),
                )
            except UnsafeURLError:
                raise
            except RetryableFetchError as exc:
                last_error = exc
                if attempt >= self.policy.max_retries:
                    break
                delay = exc.retry_after_seconds
                if delay is None:
                    delay = self._backoff(attempt)
                if deadline_monotonic is not None and time.monotonic() + delay > deadline_monotonic:
                    break
                self._sleep(delay)
            except FetchError:
                raise
        if last_error is None:  # pragma: no cover - defensive
            raise FetchError(f"fetching {url} failed without a recorded error")
        raise FetchError(
            f"{last_error.message} (after {attempts} attempt(s))",
            retryable=last_error.retryable,
            retry_after_seconds=last_error.retry_after_seconds,
            status_code=last_error.status_code,
        ) from last_error

    # -- internals ----------------------------------------------------------

    def _backoff(self, attempt: int) -> float:
        base = self.policy.retry_base_seconds
        # Jitter avoids synchronised retries across sources; timing only.
        jitter = random.uniform(0, base)  # noqa: S311
        return min(base * (2**attempt), 60.0) + jitter

    def _attempt(self, url: str, *, etag: str | None, last_modified: str | None) -> FetchResult:
        current = validate_url(url, allow_http=self.policy.allow_http)
        headers: dict[str, str] = {}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified

        for hop in range(self.policy.max_redirects + 1):
            parts = httpx.URL(current)
            host = parts.host
            port = parts.port or (443 if parts.scheme == "https" else 80)
            addresses = self._resolver(host, port)
            if not addresses:
                raise UnsafeURLError(f"{host} resolved to no usable address")

            response = self._send_pinned(parts, addresses, headers)
            if response.status_code in REDIRECT_STATUSES:
                location = response.location
                if not location:
                    raise FetchError(
                        f"redirect {response.status_code} without a Location header from {current}"
                    )
                if hop >= self.policy.max_redirects:
                    raise FetchError(
                        f"too many redirects (limit {self.policy.max_redirects}) starting at {url}"
                    )
                current = validate_url(str(parts.join(location)), allow_http=self.policy.allow_http)
                continue
            return response

        raise FetchError(
            f"too many redirects (limit {self.policy.max_redirects}) starting at {url}"
        )

    def _send_pinned(
        self, parts: httpx.URL, addresses: tuple[str, ...], headers: dict[str, str]
    ) -> FetchResult:
        host = parts.host
        request_headers = dict(headers)
        request_headers["Host"] = host_header(host, parts.port, parts.scheme)
        extensions: dict[str, Any] = {}
        if parts.scheme == "https":
            extensions["sni_hostname"] = host

        last_error: Exception | None = None
        for address in addresses:
            target = pinned_url(str(parts), address)
            try:
                with self.client().stream(
                    "GET", target, headers=request_headers, extensions=extensions
                ) as response:
                    return self._read_response(response, parts)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                last_error = exc
                continue
            except httpx.TimeoutException as exc:
                raise RetryableFetchError(f"timeout fetching {host}: {exc}") from exc
            except httpx.HTTPError as exc:
                raise RetryableFetchError(f"transport error fetching {host}: {exc}") from exc
        raise RetryableFetchError(
            f"could not connect to {host}: {last_error}" if last_error else f"no address for {host}"
        )

    def _read_response(self, response: httpx.Response, parts: httpx.URL) -> FetchResult:
        status = response.status_code
        etag = response.headers.get("etag")
        last_modified = response.headers.get("last-modified")

        if status == 304:
            return FetchResult(
                url=str(parts),
                status_code=304,
                content=None,
                etag=etag,
                last_modified=last_modified,
                not_modified=True,
                attempts=1,
                elapsed_seconds=0.0,
            )

        if status in REDIRECT_STATUSES:
            # The body of a redirect is never needed; the caller follows Location.
            return FetchResult(
                url=str(parts),
                status_code=status,
                content=None,
                etag=etag,
                last_modified=last_modified,
                not_modified=False,
                attempts=1,
                elapsed_seconds=0.0,
                location=response.headers.get("location"),
            )

        if status in RETRYABLE_STATUSES:
            retry_after = self._parse_retry_after(response.headers.get("retry-after"))
            raise RetryableFetchError(
                f"HTTP {status} from {parts.host}",
                retry_after_seconds=retry_after,
                status_code=status,
            )
        if status >= 400:
            raise FetchError(f"HTTP {status} from {parts.host}", status_code=status)

        declared = response.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > self.policy.max_response_bytes:
            raise FetchError(
                f"response from {parts.host} declares {declared} bytes, above the "
                f"{self.policy.max_response_bytes} byte limit"
            )

        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > self.policy.max_response_bytes:
                raise FetchError(
                    f"response from {parts.host} exceeded the "
                    f"{self.policy.max_response_bytes} byte limit after decompression"
                )
            chunks.append(chunk)

        return FetchResult(
            url=str(parts),
            status_code=status,
            content=b"".join(chunks),
            etag=etag,
            last_modified=last_modified,
            not_modified=False,
            attempts=1,
            elapsed_seconds=0.0,
        )

    def _parse_retry_after(self, value: str | None) -> float | None:
        if not value:
            return None
        value = value.strip()
        if value.isdigit():
            seconds = float(value)
        else:
            try:
                moment = parsedate_to_datetime(value)
            except (TypeError, ValueError):
                return None
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=UTC)
            seconds = max((moment - self._clock.now()).total_seconds(), 0.0)
        return min(seconds, float(self.policy.max_retry_after_seconds))
