#!/usr/bin/env python3
"""
retriever.py — Hybrid (BM25 + dense) multi-query retrieval with Reciprocal Rank Fusion.

  queries      = [title + first 300 chars of description] + [one per acceptance criterion]
  candidates   = chunks of the story module ∪ shared modules ∪ global ('*') chunks
  ranked lists = BM25 top-N and dense top-N for every query
  fused score  = Σ weight / (rrf_k + rank)
  then: max_per_section, drop overlapping duplicates, pack into the token budget (≤ top_k),
        re-order by (doc, line) and label D1..Dn.

  python3 -m core.rag.retriever "carts of a user" --module carts [--mode bm25|dense|hybrid]
"""
from collections import defaultdict
from dataclasses import dataclass, field

from core import config
from core.rag import embeddings
from core.rag.bm25 import tokenize
from core.rag.chunker import Chunk


@dataclass
class Passage:
    label: str
    chunk: Chunk
    score: float
    hits: list = field(default_factory=list)


def story_queries(title: str, description: str = "", acs: list = None) -> list:
    head = " ".join(x for x in (title.strip(), (description or "").strip()[:300]) if x)
    queries = [head] if head else []
    queries += [a.strip() for a in (acs or []) if a and a.strip()]
    return list(dict.fromkeys(queries))


def candidate_ids(index, module: str = None) -> list:
    if not module:
        return list(range(len(index.chunks)))
    allowed = {module, "*", *config.shared_modules()}
    return [i for i, c in enumerate(index.chunks) if c.module in allowed]


def rrf_fuse(ranked_lists: list, k: int = 60) -> dict:
    """ranked_lists: [(name, weight, [index, ...best first])] → {index: (score, [hit names])}."""
    fused = defaultdict(lambda: [0.0, []])
    for name, weight, ranking in ranked_lists:
        for rank, i in enumerate(ranking, start=1):
            fused[i][0] += weight / (k + rank)
            fused[i][1].append(f"{name}#{rank}")
    return {i: (s, h) for i, (s, h) in fused.items()}


def _overlaps(a: Chunk, b: Chunk) -> bool:
    return a.doc == b.doc and a.lines[0] <= b.lines[1] and b.lines[0] <= a.lines[1]


def select(index, fused: dict, top_k: int, token_budget: int, max_per_section: int) -> list:
    """Diversity + duplicate removal + greedy packing; returns labelled passages in reading order."""
    chosen, per_section, used = [], defaultdict(int), 0
    for i, (score, hits) in sorted(fused.items(), key=lambda x: (-x[1][0], x[0])):
        c = index.chunks[i]
        if per_section[(c.doc, c.section)] >= max_per_section:
            continue
        if any(_overlaps(c, p.chunk) for p in chosen):
            continue
        if used + c.tokens > token_budget:
            continue
        chosen.append(Passage("", c, score, hits))
        per_section[(c.doc, c.section)] += 1
        used += c.tokens
        if len(chosen) >= top_k:
            break
    chosen.sort(key=lambda p: (p.chunk.doc, p.chunk.lines[0]))
    for n, p in enumerate(chosen, start=1):
        p.label = f"D{n}"
    return chosen


def retrieve(index, queries: list, module: str = None, mode: str = "hybrid", top_k: int = None,
             query_vectors: list = None, warnings: list = None) -> tuple:
    """Return (passages, mode actually used). mode: hybrid | bm25 | dense."""
    cfg = config.rag()["retrieval"]
    top_k = top_k or cfg["top_k"]
    warnings = warnings if warnings is not None else []
    cand = candidate_ids(index, module)
    if not cand or not queries:
        return [], "off"

    use_dense = mode in ("hybrid", "dense") and index.has_vectors()
    if use_dense and query_vectors is None:
        try:
            query_vectors = embeddings.embed(queries)
        except Exception as e:
            warnings.append(f"Query embedding failed ({str(e)[:120]}) — BM25 only")
            use_dense = False
    if mode == "dense" and not use_dense:
        return [], "off"
    used_mode = "hybrid" if (use_dense and mode == "hybrid") else ("dense" if use_dense else "bm25")

    n = cfg["candidates"]
    lists = []
    for qn, q in enumerate(queries):
        if used_mode in ("hybrid", "bm25"):
            ranking = [i for i, _ in index.bm25.top(tokenize(q), cand, n)]
            lists.append((f"bm25:q{qn}", cfg["bm25_weight"], ranking))
        if used_mode in ("hybrid", "dense"):
            qv = query_vectors[qn]
            scored = sorted(((i, embeddings.cosine(qv, index.vector(index.chunks[i]))) for i in cand),
                            key=lambda x: -x[1])[:n]
            lists.append((f"dense:q{qn}", cfg["dense_weight"], [i for i, _ in scored]))
    fused = rrf_fuse(lists, cfg["rrf_k"])
    passages = select(index, fused, top_k, cfg["token_budget"], cfg["max_per_section"])
    return passages, used_mode


if __name__ == "__main__":
    import argparse
    from core.rag.index import load_index
    ap = argparse.ArgumentParser(description="Query the design-document index")
    ap.add_argument("query", nargs="+", help="one or more queries (fused)")
    ap.add_argument("--module")
    ap.add_argument("--mode", default="hybrid", choices=["hybrid", "bm25", "dense"])
    ap.add_argument("-k", type=int)
    a = ap.parse_args()
    idx = load_index()
    warn = list(idx.warnings)
    ps, used = retrieve(idx, a.query, a.module, a.mode, a.k, warnings=warn)
    for w in warn:
        print(f"⚠ {w}")
    print(f"mode={used}  passages={len(ps)}")
    for p in ps:
        print(f"[{p.label}] {p.score:.4f} {p.chunk.doc} › {p.chunk.section} (L{p.chunk.lines[0]}-{p.chunk.lines[1]})  {','.join(p.hits[:4])}")
