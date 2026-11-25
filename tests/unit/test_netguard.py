"""Egress policy: URL shape, address classification and DNS answers."""

from __future__ import annotations

import ipaddress
import socket

import pytest

from daily_intelligence.errors import UnsafeURLError
from daily_intelligence.utils.netguard import (
    host_header,
    is_public_address,
    pinned_url,
    resolve_public_addresses,
    validate_url,
)

PUBLIC_V4 = "93.184.216.34"
PUBLIC_V6 = "2606:4700:4700::1111"


def test_accepts_public_https_urls() -> None:
    assert validate_url("https://example.com/feed.xml") == "https://example.com/feed.xml"
    assert validate_url(f"https://[{PUBLIC_V6}]/feed") == f"https://[{PUBLIC_V6}]/feed"
    assert validate_url(f"https://{PUBLIC_V4}/feed") == f"https://{PUBLIC_V4}/feed"


def test_rejects_plain_http_unless_allowed() -> None:
    with pytest.raises(UnsafeURLError, match="plain HTTP"):
        validate_url("http://example.com/feed")
    assert validate_url("http://example.com/feed", allow_http=True) == "http://example.com/feed"


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/feed",
        "file:///etc/passwd",
        "https://user:pass@example.com/feed",
        "https://example.com:8443/feed",
        "https://localhost/feed",
        "https://metadata.google.internal/",
        "https://printer.local/feed",
        "https://service.internal/feed",
        "https://example.com/a b",
        "https:///feed",
    ],
)
def test_rejects_unsafe_shapes(url: str) -> None:
    with pytest.raises(UnsafeURLError):
        validate_url(url)


def test_rejects_private_ip_literals() -> None:
    for url in (
        "https://127.0.0.1/feed",
        "https://10.0.0.1/feed",
        "https://192.168.1.1/feed",
        "https://169.254.169.254/latest/meta-data",
        "https://[::1]/feed",
        "https://[fe80::1]/feed",
        "https://[::ffff:192.168.1.1]/feed",
    ):
        with pytest.raises(UnsafeURLError):
            validate_url(url)


@pytest.mark.parametrize(
    "address, expected",
    [
        ("93.184.216.34", True),
        (PUBLIC_V6, True),
        ("127.0.0.1", False),
        ("10.1.2.3", False),
        ("172.16.0.1", False),
        ("192.168.0.1", False),
        ("169.254.169.254", False),
        ("224.0.0.1", False),
        ("0.0.0.0", False),  # noqa: S104 - classification input, never bound
        ("::1", False),
        ("::", False),
        ("::ffff:10.0.0.1", False),
    ],
)
def test_address_classification(address: str, expected: bool) -> None:
    assert is_public_address(ipaddress.ip_address(address)) is expected


def _fake_getaddrinfo(*answers: str):
    def _resolver(host: str, port: int, **kwargs: object) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (answer, port)) for answer in answers]

    return _resolver


def test_resolve_accepts_public_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "daily_intelligence.utils.netguard.socket.getaddrinfo",
        _fake_getaddrinfo(PUBLIC_V4, PUBLIC_V4),
    )
    assert resolve_public_addresses("example.com", 443) == (PUBLIC_V4,)


def test_resolve_rejects_any_private_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "daily_intelligence.utils.netguard.socket.getaddrinfo",
        _fake_getaddrinfo(PUBLIC_V4, "10.0.0.7"),
    )
    with pytest.raises(UnsafeURLError, match="non-public address"):
        resolve_public_addresses("rebind.example", 443)


def test_resolve_rejects_empty_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "daily_intelligence.utils.netguard.socket.getaddrinfo",
        _fake_getaddrinfo(),
    )
    with pytest.raises(UnsafeURLError, match="did not resolve"):
        resolve_public_addresses("example.com", 443)


def test_resolve_wraps_dns_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail(*args: object, **kwargs: object) -> list[tuple[object, ...]]:
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(
        "daily_intelligence.utils.netguard.socket.getaddrinfo",
        _fail,
    )
    with pytest.raises(UnsafeURLError, match="cannot resolve"):
        resolve_public_addresses("missing.example", 443)


def test_resolve_does_not_query_dns_for_literals(monkeypatch: pytest.MonkeyPatch) -> None:
    def _unexpected(*args: object, **kwargs: object) -> list[tuple[object, ...]]:
        raise AssertionError("DNS must not be queried for an IP literal")

    monkeypatch.setattr(
        "daily_intelligence.utils.netguard.socket.getaddrinfo",
        _unexpected,
    )
    assert resolve_public_addresses(PUBLIC_V4, 443) == (PUBLIC_V4,)
    with pytest.raises(UnsafeURLError):
        resolve_public_addresses("127.0.0.1", 443)


def test_host_header_omits_default_ports() -> None:
    assert host_header("example.com", None, "https") == "example.com"
    assert host_header("example.com", 443, "https") == "example.com"
    assert host_header("example.com", 80, "http") == "example.com"
    assert host_header("example.com", 8443, "https") == "example.com:8443"


def test_pinned_url_preserves_path_query_and_port() -> None:
    assert pinned_url("https://example.com/a/b?x=1", PUBLIC_V4) == (f"https://{PUBLIC_V4}/a/b?x=1")
    assert pinned_url("https://example.com:8443/a", PUBLIC_V4) == (f"https://{PUBLIC_V4}:8443/a")
    assert pinned_url(f"https://[{PUBLIC_V6}]/a", PUBLIC_V6) == f"https://[{PUBLIC_V6}]/a"
    assert pinned_url("https://example.com", PUBLIC_V4) == f"https://{PUBLIC_V4}/"
