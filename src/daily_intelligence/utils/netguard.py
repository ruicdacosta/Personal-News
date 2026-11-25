"""Egress safety policy.

Every outbound feed request passes through these checks: URL shape, then every
address the hostname resolves to. Requests are pinned to a validated address, so
a DNS answer that changes between validation and connection cannot redirect the
request to an internal service.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

from daily_intelligence.errors import UnsafeURLError

ALLOWED_PORTS = frozenset({80, 443})
BLOCKED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "metadata",
        "metadata.google.internal",
        "instance-data",
        "kubernetes.default",
    }
)
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
MAX_URL_LENGTH = 2048


def _as_ip(value: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(value)
    except ValueError:
        return None


def is_public_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True only for addresses that are safe to reach on the public internet."""
    candidate: ipaddress.IPv4Address | ipaddress.IPv6Address = address
    if isinstance(candidate, ipaddress.IPv6Address) and candidate.ipv4_mapped is not None:
        candidate = candidate.ipv4_mapped
    return not (
        candidate.is_private
        or candidate.is_loopback
        or candidate.is_link_local
        or candidate.is_multicast
        or candidate.is_reserved
        or candidate.is_unspecified
    )


def validate_url(url: str, *, allow_http: bool = False) -> str:
    """Validate scheme, credentials, port and hostname. Returns the URL unchanged."""
    if not url or len(url) > MAX_URL_LENGTH:
        raise UnsafeURLError("feed URL is empty or longer than 2048 characters")
    if any(character.isspace() for character in url):
        raise UnsafeURLError("feed URL contains whitespace")

    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise UnsafeURLError(f"unsupported URL scheme {scheme!r}; only http and https are allowed")
    if scheme == "http" and not allow_http:
        raise UnsafeURLError(
            "plain HTTP is disabled by policy; publish the feed over HTTPS or set "
            "collection.allow_http: true deliberately"
        )
    if parts.username or parts.password:
        raise UnsafeURLError("URLs with embedded credentials are not allowed")
    hostname = (parts.hostname or "").strip().lower()
    if not hostname:
        raise UnsafeURLError("URL has no hostname")
    try:
        port = parts.port
    except ValueError as exc:
        raise UnsafeURLError(f"URL has an invalid port: {exc}") from exc
    if port is not None and port not in ALLOWED_PORTS:
        raise UnsafeURLError(f"port {port} is not allowed; only 80 and 443 are permitted")
    if hostname in BLOCKED_HOSTNAMES or hostname.endswith(BLOCKED_SUFFIXES):
        raise UnsafeURLError(f"hostname {hostname!r} is blocked by policy")

    literal = _as_ip(hostname)
    if literal is not None and not is_public_address(literal):
        raise UnsafeURLError(f"address {hostname} is not a public address")
    return url


def resolve_public_addresses(host: str, port: int) -> tuple[str, ...]:
    """Resolve ``host`` and return its addresses, rejecting any non-public answer.

    Rejecting the whole answer set when even one address is private is deliberate:
    a hostname that resolves to both public and private addresses is either
    misconfigured or attempting DNS rebinding, and neither is safe to follow.
    """
    literal = _as_ip(host)
    if literal is not None:
        if not is_public_address(literal):
            raise UnsafeURLError(f"address {host} is not a public address")
        return (str(literal),)

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"cannot resolve {host}: {exc.strerror or exc}") from exc

    addresses: list[str] = []
    for info in infos:
        raw = info[4][0]
        if not isinstance(raw, str):
            continue
        candidate = raw
        parsed = _as_ip(candidate)
        if parsed is None:
            continue
        if not is_public_address(parsed):
            raise UnsafeURLError(
                f"{host} resolves to the non-public address {candidate}; refusing to connect"
            )
        text = str(parsed)
        if text not in addresses:
            addresses.append(text)
    if not addresses:
        raise UnsafeURLError(f"{host} did not resolve to any usable address")
    return tuple(addresses)


def host_header(host: str, port: int | None, scheme: str) -> str:
    """Build the Host header that preserves the original virtual host."""
    default_port = 443 if scheme == "https" else 80
    if port is None or port == default_port:
        return host
    return f"{host}:{port}"


def pinned_url(original: str, address: str) -> str:
    """Rewrite a URL to connect to ``address`` while keeping path and query."""
    parts = urlsplit(original)
    literal = f"[{address}]" if ":" in address else address
    port = f":{parts.port}" if parts.port is not None else ""
    path = parts.path or "/"
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme}://{literal}{port}{path}{query}"
