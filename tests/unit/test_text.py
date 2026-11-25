"""Plain-text reduction, Unicode handling and phrase matching."""

from __future__ import annotations

from daily_intelligence.processing.text import (
    collapse_whitespace,
    content_hash,
    count_phrase,
    fold_accents,
    fold_for_matching,
    normalize_title,
    normalize_unicode,
    phrase_pattern,
    strip_html,
    title_hash,
    truncate_words,
)


def test_strip_html_removes_markup_and_scripts() -> None:
    html = "<p>Hello <strong>world</strong>.</p><script>alert('x')</script><style>p{}</style>"
    assert strip_html(html) == "Hello world."


def test_strip_html_decodes_entities() -> None:
    assert strip_html("Fish &amp; chips &mdash; today") == "Fish & chips — today"


def test_strip_html_survives_malformed_markup() -> None:
    assert strip_html("<p>Unclosed <b>bold") == "Unclosed bold"


def test_strip_html_of_empty_input() -> None:
    assert strip_html(None) == ""
    assert strip_html("") == ""


def test_collapse_whitespace() -> None:
    assert collapse_whitespace("  a\n\t b  ") == "a b"


def test_normalize_unicode_removes_zero_width_and_controls() -> None:
    assert normalize_unicode("a\u200bb\x00c") == "abc"


def test_fold_accents() -> None:
    assert fold_accents("eleições, ação, coração") == "eleicoes, acao, coracao"
    assert fold_for_matching("PORTUGUÊS") == "portugues"


def test_normalize_title_collapses_punctuation() -> None:
    assert normalize_title("  Hello,   World!  ") == "hello world"
    assert normalize_title("Eleições 2026 — Resultado") == "eleições 2026 resultado"


def test_hashes_are_stable_and_distinct() -> None:
    assert title_hash("abc") == title_hash("abc")
    assert title_hash("abc") != title_hash("abd")
    assert content_hash("a", None, "b") == content_hash("a", "", "b")


def test_truncate_words_keeps_word_boundaries() -> None:
    assert truncate_words("one two three four", 10) == "one two"
    assert truncate_words("short", 10) == "short"
    assert truncate_words("abcdefghij", 4) == "abcd"


def test_phrase_matching_respects_word_boundaries() -> None:
    assert count_phrase("ai is here", "ai") == 1
    assert count_phrase("said the model", "ai") == 0
    assert count_phrase("the uav flew", "UAV") == 1


def test_phrase_matching_is_accent_insensitive() -> None:
    assert (
        phrase_pattern("eleições").search(fold_for_matching("As ELEICOES foram justas")) is not None
    )
    assert count_phrase(fold_for_matching("energia eólica offshore"), "energia eolica") == 1
