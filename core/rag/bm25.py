#!/usr/bin/env python3
"""
bm25.py — Tokenizer and BM25 Okapi ranking (standard library only).

The tokenizer is tuned for API design text: paths such as /carts/user/{userId} produce the
path parts and the placeholder, camelCase identifiers also produce their parts, and HTTP status
codes are kept as tokens.
"""
import math
import re
from collections import Counter

STOP_WORDS = set("""
a an and are as at be been but by can could did do does for from had has have how i if in into is
it its may might must no not of on or our shall should so than that the their them then there these
they this those to was we were what when where which while who will with would you your
""".split())

_WORD = re.compile(r"[a-z0-9_{}]+")
_CAMEL = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+")


def _stem(t: str) -> str:
    """Very light suffix stripping so that cart/carts, delete/deleted/deleting meet."""
    if len(t) <= 3 or not t.isalpha():
        return t
    for suffix in ("ies", "ing", "ed", "es", "s"):
        if t.endswith(suffix) and len(t) - len(suffix) >= 3:
            t = t[: -len(suffix)] + ("y" if suffix == "ies" else "")
            break
    return t[:-1] if t.endswith("e") and len(t) > 4 else t


def tokenize(text: str) -> list:
    tokens = []
    for raw in re.split(r"[^A-Za-z0-9_{}]+", text):
        if not raw:
            continue
        parts = [raw.lower()]
        inner = raw.strip("{}")
        if inner != raw:
            parts.append(inner.lower())                       # {userId} → {userid}, userid
        camel = _CAMEL.findall(inner)
        if len(camel) > 1:
            parts += [c.lower() for c in camel]               # userId → user, id
        for p in parts:
            for w in _WORD.findall(p):
                if w in STOP_WORDS or (len(w) == 1 and not w.isdigit()):
                    continue
                tokens.append(_stem(w) if not w.startswith("{") else w)
    return tokens


class BM25:
    def __init__(self, documents: list, k1: float = 1.5, b: float = 0.75):
        """documents: list of token lists."""
        self.k1, self.b = k1, b
        self.docs = [Counter(d) for d in documents]
        self.lengths = [len(d) for d in documents]
        self.n = len(documents)
        self.avgdl = (sum(self.lengths) / self.n) if self.n else 0.0
        df = Counter()
        for d in self.docs:
            df.update(d.keys())
        self.idf = {t: math.log((self.n - f + 0.5) / (f + 0.5) + 1.0) for t, f in df.items()}

    def score(self, query_tokens: list, i: int) -> float:
        doc, dl, s = self.docs[i], self.lengths[i], 0.0
        for t in set(query_tokens):
            f = doc.get(t)
            if not f:
                continue
            s += self.idf[t] * f * (self.k1 + 1) / (f + self.k1 * (1 - self.b + self.b * dl / (self.avgdl or 1)))
        return s

    def top(self, query_tokens: list, candidates=None, n: int = 20) -> list:
        """Return [(index, score)] best first, only scores > 0."""
        idx = range(self.n) if candidates is None else candidates
        scored = [(i, self.score(query_tokens, i)) for i in idx]
        scored = [x for x in scored if x[1] > 0]
        scored.sort(key=lambda x: -x[1])
        return scored[:n]
