"""URL canonicalisation and link safety."""

from __future__ import annotations

import pytest

from daily_intelligence.processing.urls import (
    canonicalize_url,
    domain_of,
    is_safe_link,
    url_hash,
)


def test_lowercases_scheme_and_host_and_drops_fragment() -> None:
    assert (
        canonicalize_url("HTTPS://Example.COM/Path/To/Story#section")
        == "https://example.com/Path/To/Story"
    )


def test_preserves_path_case() -> None:
    assert canonicalize_url("https://example.com/CaseSensitive") == (
        "https://example.com/CaseSensitive"
    )


def test_drops_tracking_parameters_but_keeps_meaningful_ones() -> None:
    canonical = canonicalize_url(
        "https://example.com/a?utm_source=rss&utm_medium=feed&id=42&b=2&fbclid=x"
    )
    assert canonical == "https://example.com/a?id=42&b=2"


def test_keeps_signed_urls_intact() -> None:
    signed = "https://cdn.example.com/file?X-Amz-Signature=abc123&X-Amz-Date=20261125"
    assert canonicalize_url(signed) == signed


def test_drops_default_ports_and_keeps_others() -> None:
    assert canonicalize_url("https://example.com:443/a") == "https://example.com/a"
    assert canonicalize_url("http://example.com:80/a") == "http://example.com/a"
    assert canonicalize_url("https://example.com:8443/a") == "https://example.com:8443/a"


def test_resolves_relative_urls_against_a_base() -> None:
    assert canonicalize_url("/story/1", base="https://example.com/section/") == (
        "https://example.com/story/1"
    )


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        "javascript:alert(1)",
        "ftp://example.com/feed",
        "file:///etc/passwd",
        "https://user:password@example.com/feed",
        "https://example.com/a b",
        "https://",
        "https://example.com/" + "a" * 3000,
    ],
)
def test_rejects_unusable_urls(raw: str | None) -> None:
    assert canonicalize_url(raw) is None


def test_rejects_invalid_port() -> None:
    assert canonicalize_url("https://example.com:not-a-port/feed") is None


def test_url_hash_is_stable() -> None:
    assert url_hash("https://example.com/a") == url_hash("https://example.com/a")
    assert url_hash("https://example.com/a") != url_hash("https://example.com/b")


def test_is_safe_link() -> None:
    assert is_safe_link("https://example.com/story")
    assert is_safe_link("http://example.com/story")
    assert not is_safe_link("javascript:alert(1)")
    assert not is_safe_link("https://user:pass@example.com/")
    assert not is_safe_link("https://example.com/with space")
    assert not is_safe_link(None)


def test_domain_of() -> None:
    assert domain_of("https://News.Example.COM/a") == "news.example.com"
    assert domain_of("not a url") == ""
