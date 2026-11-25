"""URL canonicalisation and link safety.

Canonicalisation is used for storage and duplicate detection only. The original
link is always retained for attribution, because rewriting a publisher's URL can
break signed or case-sensitive paths.
"""

from __future__ import annotations

import hashlib
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

TRACKING_PARAMETERS = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "vero_id",
        "oly_anon_id",
        "oly_enc_id",
        "_hsenc",
        "_hsmi",
        "ref_src",
        "ref_url",
        "cmpid",
        "ocid",
    }
)
TRACKING_PREFIXES = ("utm_", "pk_", "mtm_")
MAX_URL_LENGTH = 2048


def _filter_query(query: str) -> str:
    if not query:
        return ""
    pairs = parse_qsl(query, keep_blank_values=True)
    kept = [
        (key, value)
        for key, value in pairs
        if key.lower() not in TRACKING_PARAMETERS and not key.lower().startswith(TRACKING_PREFIXES)
    ]
    return urlencode(kept, doseq=True)


def canonicalize_url(raw: str | None, *, base: str | None = None) -> str | None:
    """Return a canonical http(s) URL, or ``None`` if it cannot be used safely."""
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate or len(candidate) > MAX_URL_LENGTH:
        return None
    if any(character.isspace() for character in candidate):
        return None
    if base:
        candidate = urljoin(base, candidate)

    try:
        parts = urlsplit(candidate)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        return None
    if parts.username or parts.password:
        return None

    host = (parts.hostname or "").strip().lower().rstrip(".")
    if not host:
        return None
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    try:
        port = parts.port
    except ValueError:
        return None

    literal_host = f"[{host}]" if ":" in host else host
    if port is None or (scheme == "https" and port == 443) or (scheme == "http" and port == 80):
        netloc = literal_host
    else:
        netloc = f"{literal_host}:{port}"

    path = parts.path or "/"
    return urlunsplit((scheme, netloc, path, _filter_query(parts.query), ""))


def url_hash(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()


def is_safe_link(url: str | None) -> bool:
    """True when a URL is safe to render as a clickable link."""
    if not url or len(url) > MAX_URL_LENGTH:
        return False
    if any(character.isspace() or ord(character) < 0x20 for character in url):
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return bool(
        parts.scheme.lower() in {"http", "https"}
        and parts.hostname
        and not parts.username
        and not parts.password
    )


def domain_of(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
