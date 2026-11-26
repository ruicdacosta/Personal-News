"""Pure-Python TF-IDF vectors and cosine similarity.

The MVP deliberately avoids numpy/scikit-learn: the corpus per run is small
(bounded by the dedupe candidate cap), and a deterministic pure-Python
implementation is easier to audit and keeps the runtime image slim.

A document is a weighted bag of terms. Title terms count more than description
terms, as configured in ``ranking.dedupe``. Vectors are L2-normalised, so the
cosine is a plain dot product.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Mapping, Sequence

from daily_intelligence.processing.text import fold_for_matching

_TOKEN = re.compile(r"[a-z0-9]+")
MIN_TOKEN_LENGTH = 2


def tokenize(value: str) -> tuple[str, ...]:
    """Lowercase, accent-folded word tokens; single characters are dropped."""
    folded = fold_for_matching(value)
    return tuple(token for token in _TOKEN.findall(folded) if len(token) >= MIN_TOKEN_LENGTH)


def weighted_terms(
    title: str,
    description: str | None,
    *,
    title_weight: float,
    description_weight: float,
) -> dict[str, float]:
    """Weighted term counts for one document."""
    terms: dict[str, float] = {}
    for token in tokenize(title):
        terms[token] = terms.get(token, 0.0) + title_weight
    if description:
        for token in tokenize(description):
            terms[token] = terms.get(token, 0.0) + description_weight
    return {term: count for term, count in terms.items() if count > 0}


class TfidfIndex:
    """Deterministic TF-IDF index over a fixed sequence of documents."""

    def __init__(self, documents: Sequence[Mapping[str, float]]) -> None:
        self._documents = [dict(document) for document in documents]
        document_count = len(self._documents)
        frequencies: dict[str, int] = {}
        for document in self._documents:
            for term in document:
                frequencies[term] = frequencies.get(term, 0) + 1
        self._idf = {
            term: math.log((1 + document_count) / (1 + count)) + 1.0
            for term, count in sorted(frequencies.items())
        }
        self._vectors = [self._vectorise(document) for document in self._documents]

    def _vectorise(self, document: Mapping[str, float]) -> dict[str, float]:
        if not document:
            return {}
        weighted = {term: count * self._idf.get(term, 1.0) for term, count in document.items()}
        norm = math.sqrt(sum(value * value for value in weighted.values()))
        if norm <= 0:
            return {}
        return {term: value / norm for term, value in sorted(weighted.items())}

    def __len__(self) -> int:
        return len(self._vectors)

    def vector(self, index: int) -> dict[str, float]:
        return self._vectors[index]

    def similarity(self, left: int, right: int) -> float:
        """Cosine similarity in ``[0, 1]`` (TF-IDF vectors are non-negative)."""
        if left == right:
            return 1.0
        first = self._vectors[left]
        second = self._vectors[right]
        if not first or not second:
            return 0.0
        if len(first) > len(second):
            first, second = second, first
        total = sum(value * second.get(term, 0.0) for term, value in first.items())
        return max(0.0, min(1.0, total))


def cosine_similarity(left: Iterable[float], right: Iterable[float]) -> float:
    """Cosine similarity for two raw vectors, used by tests and small callers."""
    first = list(left)
    second = list(right)
    if len(first) != len(second) or not first:
        return 0.0
    dot = sum(a * b for a, b in zip(first, second, strict=True))
    norm_first = math.sqrt(sum(a * a for a in first))
    norm_second = math.sqrt(sum(b * b for b in second))
    if norm_first <= 0 or norm_second <= 0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_first * norm_second)))
