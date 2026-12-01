"""Pure-Python BM25 with a small deterministic tokenizer."""
from __future__ import annotations

import math
import re
from collections import Counter

STOPWORDS = frozenset(
    "a an and are as at be but by for from has have if in into is it its of on or that the their then "
    "there these this to was were will with when not no add use used using new via also can should "
    "we our you your i so than which who what how any all each".split()
)
_CAMEL = re.compile(r"([a-z0-9])([A-Z])")
_WORDS = re.compile(r"[A-Za-z0-9]+")


def stem(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 5 and word.endswith("ing"):
        return word[:-3]
    if len(word) > 4 and word.endswith("ed"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def tokenize(text: str) -> list[str]:
    out: list[str] = []
    for raw in _WORDS.findall(text):
        for part in _CAMEL.sub(r"\1 \2", raw).split():
            word = part.lower()
            if len(word) < 2 or word.isdigit() or word in STOPWORDS:
                continue
            out.append(stem(word))
    return out


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.n = len(docs)
        self.lengths = [len(d) for d in docs]
        self.avg = (sum(self.lengths) / self.n) if self.n else 0.0
        self.postings: dict[str, list[tuple[int, int]]] = {}
        for idx, doc in enumerate(docs):
            for term, tf in sorted(Counter(doc).items()):
                self.postings.setdefault(term, []).append((idx, tf))

    def idf(self, term: str) -> float:
        df = len(self.postings.get(term, ()))
        return math.log(1 + (self.n - df + 0.5) / (df + 0.5)) if df else 0.0

    def scores(self, query: list[str]) -> dict[int, float]:
        result: dict[int, float] = {}
        for term in sorted(set(query)):
            idf = self.idf(term)
            for idx, tf in self.postings.get(term, ()):
                norm = 1 - self.b + self.b * (self.lengths[idx] / self.avg if self.avg else 1)
                result[idx] = result.get(idx, 0.0) + idf * tf * (self.k1 + 1) / (tf + self.k1 * norm)
        return result

    def matched_terms(self, idx: int, query: list[str], limit: int = 3) -> list[str]:
        hits = []
        for term in sorted(set(query)):
            for doc_idx, tf in self.postings.get(term, ()):
                if doc_idx == idx:
                    hits.append((-self.idf(term) * tf, term))
        return [term for _, term in sorted(hits)[:limit]]
