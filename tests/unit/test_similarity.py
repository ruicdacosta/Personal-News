"""TF-IDF vectors, tokenisation and cosine similarity."""

from __future__ import annotations

import math

import pytest

from daily_intelligence.processing.similarity import (
    TfidfIndex,
    cosine_similarity,
    tokenize,
    weighted_terms,
)


def test_tokenize_folds_case_and_accents() -> None:
    assert tokenize("Eleições em Portugal — 2026!") == ("eleicoes", "em", "portugal", "2026")


def test_tokenize_drops_single_characters() -> None:
    assert tokenize("a b c word") == ("word",)


def test_weighted_terms_prioritise_the_title() -> None:
    terms = weighted_terms(
        "solar power",
        "solar power grid",
        title_weight=0.65,
        description_weight=0.35,
    )
    assert terms["solar"] == pytest.approx(1.0)
    assert terms["power"] == pytest.approx(1.0)
    assert terms["grid"] == pytest.approx(0.35)


def test_identical_documents_have_similarity_one() -> None:
    index = TfidfIndex(
        [
            {"wind": 1.0, "turbine": 1.0},
            {"wind": 1.0, "turbine": 1.0},
        ]
    )
    assert index.similarity(0, 1) == pytest.approx(1.0)


def test_unrelated_documents_have_zero_similarity() -> None:
    index = TfidfIndex(
        [
            {"wind": 1.0},
            {"satellite": 1.0},
        ]
    )
    assert index.similarity(0, 1) == 0.0


def test_partial_overlap_is_between_zero_and_one() -> None:
    index = TfidfIndex(
        [
            {"wind": 1.0, "turbine": 1.0},
            {"wind": 1.0, "solar": 1.0},
        ]
    )
    value = index.similarity(0, 1)
    assert 0.0 < value < 1.0


def test_empty_documents_are_safe() -> None:
    index = TfidfIndex([{}, {"wind": 1.0}])
    assert index.similarity(0, 1) == 0.0
    assert index.similarity(0, 0) == 1.0


def test_index_is_deterministic() -> None:
    documents = [
        {"wind": 1.0, "turbine": 1.0},
        {"wind": 1.0, "solar": 1.0},
        {"battery": 1.0},
    ]
    first = TfidfIndex(documents)
    second = TfidfIndex(documents)
    assert [first.vector(i) for i in range(3)] == [second.vector(i) for i in range(3)]


def test_raw_cosine_similarity() -> None:
    assert cosine_similarity([1, 0], [1, 0]) == pytest.approx(1.0)
    assert cosine_similarity([1, 0], [0, 1]) == 0.0
    assert cosine_similarity([1, 1], [1, 1]) == pytest.approx(1.0)
    assert cosine_similarity([0, 0], [1, 1]) == 0.0
    assert cosine_similarity([1], [1, 2]) == 0.0
    assert math.isclose(cosine_similarity([3, 4], [3, 4]), 1.0)
