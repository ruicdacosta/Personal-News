"""Text normalisation and safe HTML reduction.

Feed content is untrusted. It is reduced to plain text here, bounded in size and
normalised, and only escaped for Discord at the presentation layer.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from html.parser import HTMLParser

_WHITESPACE = re.compile(r"\s+")
_ZERO_WIDTH = re.compile(r"[\u200b-\u200f\u202a-\u202e\ufeff\u2060]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BLOCK_TAGS = frozenset(
    {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "section"}
)
_SKIP_TAGS = frozenset({"script", "style", "noscript", "iframe", "object", "embed", "svg"})


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip_stack: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip_stack.append(tag)
        elif tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if self._skip_stack and tag == self._skip_stack[-1]:
            self._skip_stack.pop()
        elif tag in _BLOCK_TAGS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._skip_stack:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


def collapse_whitespace(value: str) -> str:
    return _WHITESPACE.sub(" ", value).strip()


def strip_html(value: str | None) -> str:
    """Reduce an HTML fragment to collapsed plain text."""
    if not value:
        return ""
    parser = _TextExtractor()
    try:
        parser.feed(value)
        parser.close()
    except Exception:  # malformed markup must never crash collection
        return collapse_whitespace(re.sub(r"<[^>]+>", " ", value))
    return collapse_whitespace(parser.text())


def normalize_unicode(value: str) -> str:
    """NFKC-normalise, drop control and zero-width characters, collapse spaces."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", value)
    text = _ZERO_WIDTH.sub("", text)
    text = text.replace("\x00", "")
    text = _CONTROL.sub(" ", text)
    return collapse_whitespace(text)


def fold_accents(value: str) -> str:
    """Remove combining marks so that 'eleições' and 'eleicoes' match."""
    decomposed = unicodedata.normalize("NFKD", value)
    return "".join(character for character in decomposed if not unicodedata.combining(character))


def normalize_title(value: str) -> str:
    """Canonical form used for exact-title duplicate detection."""
    text = normalize_unicode(strip_html(value)).casefold()
    text = re.sub(r"[^\w\s]", " ", text)
    return collapse_whitespace(text)


def title_hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def content_hash(*parts: str | None) -> str:
    digest = hashlib.sha256()
    for part in parts:
        digest.update((part or "").encode("utf-8"))
        digest.update(b"\x1f")
    return digest.hexdigest()


def truncate_words(value: str, limit: int) -> str:
    """Truncate at a word boundary without inventing content."""
    text = value.strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,;:-")


def phrase_pattern(phrase: str) -> re.Pattern[str]:
    """Case- and accent-insensitive whole-phrase matcher."""
    folded = fold_accents(normalize_unicode(phrase)).casefold().strip()
    return re.compile(r"(?<!\w)" + re.escape(folded) + r"(?!\w)", re.IGNORECASE)


def count_phrase(text_folded: str, phrase: str) -> int:
    """Count occurrences of a phrase, capped by the caller via ``min``."""
    pattern = phrase_pattern(phrase)
    return len(pattern.findall(text_folded))


def fold_for_matching(value: str) -> str:
    return fold_accents(normalize_unicode(value)).casefold()
