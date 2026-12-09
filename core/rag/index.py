#!/usr/bin/env python3
"""
index.py — The design-document index: chunks, BM25 statistics and embedding vectors.

The index is stored as JSON (rag.index_file, default cache/rag_index.json in the agent folder,
one file per target repository). refresh() re-chunks only files whose SHA-256 changed and embeds
only chunks whose text is new, so editing one design document costs one small embedding call.

  python3 -m core.rag.index --stats | --refresh | --rebuild
"""
import fnmatch
import hashlib
import json
import time
from pathlib import Path

from core import config
from core.rag import embeddings
from core.rag.bm25 import BM25, tokenize
from core.rag.chunker import Chunk, chunk_markdown

VERSION = 1


def _index_path() -> Path:
    cfg = config.rag()
    root = config.repo_root()
    name = cfg["index_file"]
    path = Path(name) if Path(name).is_absolute() else config.AGENT_ROOT / name
    # one index per target repository
    tag = hashlib.sha256(str(root).encode()).hexdigest()[:8]
    return path.with_name(f"{path.stem}-{root.name}-{tag}{path.suffix}")


def _sha_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def discover_sources() -> list:
    """Repo-relative POSIX paths of every design source matched by rag.sources."""
    cfg, root = config.rag(), config.repo_root()
    found = set()
    for pattern in cfg["sources"]:
        for p in root.glob(pattern):
            if p.is_file():
                rel = p.relative_to(root).as_posix()
                if not any(fnmatch.fnmatch(rel, ex) for ex in cfg["exclude"]):
                    found.add(rel)
    return sorted(found)


def module_for(rel_path: str) -> str:
    """Module of a document: rag.module_map → front matter (set by the chunker) → file/folder
    name contains a configured module name → '*' (global)."""
    cfg = config.rag()
    for pattern, module in cfg.get("module_map", {}).items():
        if fnmatch.fnmatch(rel_path, pattern):
            return module
    parts = [p.lower() for p in Path(rel_path).with_suffix("").parts]
    names = sorted(config.modules(), key=len, reverse=True)
    for part in reversed(parts):
        for name in names:
            if name.lower() in part.replace("_", "-").split("-") or part == name.lower():
                return name
    return "*"


class RagIndex:
    def __init__(self):
        self.path = _index_path()
        self.files, self.chunks, self.vectors = {}, [], {}
        self.embedding_model = embeddings.model_id()
        self.chunk_config = dict(config.rag()["chunk"])
        self.stats = {}
        self._bm25 = None
        self.warnings = []

    # ── persistence ──────────────────────────────────────────────
    def load(self) -> "RagIndex":
        try:
            data = json.loads(self.path.read_text())
            if data.get("version") != VERSION:
                raise ValueError("index version changed")
            self.files = data["files"]
            self.chunks = [Chunk.from_dict(c) for c in data["chunks"]]
            self.vectors = data.get("vectors", {})
            if data.get("embedding_model") != self.embedding_model:
                self.vectors = {}                      # model changed → re-embed everything
            if data.get("chunk_config") != self.chunk_config:
                self.files = {}                        # chunking changed → re-chunk (vectors reused by sha)
        except FileNotFoundError:
            pass
        except (ValueError, KeyError, TypeError) as e:
            self.warnings.append(f"Index rebuilt ({e})")
            self.files, self.chunks, self.vectors = {}, [], {}
        return self

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {"version": VERSION, "repo_root": str(config.repo_root()),
                "embedding_model": self.embedding_model, "chunk_config": self.chunk_config, "files": self.files,
                "chunks": [c.to_dict() for c in self.chunks], "vectors": self.vectors}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(self.path)

    # ── build / refresh ──────────────────────────────────────────
    def refresh(self, rebuild: bool = False) -> dict:
        started = time.time()
        cfg, root = config.rag(), config.repo_root()
        if rebuild:
            self.files, self.chunks, self.vectors = {}, [], {}
        sources = discover_sources()
        current = {rel: _sha_file(root / rel) for rel in sources}
        changed = [rel for rel in sources if self.files.get(rel) != current[rel]]
        removed = [rel for rel in self.files if rel not in current]

        keep = [c for c in self.chunks if c.doc in current and c.doc not in changed]
        for rel in changed:
            keep += chunk_markdown((root / rel).read_text(encoding="utf-8", errors="replace"), rel,
                                   module=module_for(rel), **cfg["chunk"])
        order = {rel: i for i, rel in enumerate(sources)}
        keep.sort(key=lambda c: (order.get(c.doc, 0), c.lines[0]))
        self.chunks, self.files = keep, current

        embedded = 0
        if embeddings.enabled():
            missing = list(dict.fromkeys(c.sha for c in self.chunks if c.sha not in self.vectors))
            if missing:
                by_sha = {c.sha: c for c in self.chunks}
                try:
                    vecs = embeddings.embed([by_sha[s].indexed_text() for s in missing])
                    self.vectors.update(dict(zip(missing, vecs)))
                    embedded = len(missing)
                except Exception as e:                  # retrieval falls back to BM25
                    self.warnings.append(f"Embeddings unavailable ({str(e)[:160]}) — BM25 only")
        live = {c.sha for c in self.chunks}
        self.vectors = {k: v for k, v in self.vectors.items() if k in live}
        self._bm25 = None
        if changed or removed or embedded or rebuild or not self.path.exists():
            self.save()
        self.stats = {"documents": len(sources), "chunks": len(self.chunks), "changed_files": len(changed),
                      "removed_files": len(removed), "embedded_chunks": embedded,
                      "vectors": len(self.vectors), "seconds": round(time.time() - started, 2)}
        return self.stats

    # ── accessors ────────────────────────────────────────────────
    @property
    def bm25(self) -> BM25:
        if self._bm25 is None:
            self._bm25 = BM25([tokenize(c.indexed_text()) for c in self.chunks])
        return self._bm25

    def has_vectors(self) -> bool:
        return bool(self.chunks) and all(c.sha in self.vectors for c in self.chunks)

    def vector(self, chunk: Chunk):
        return self.vectors.get(chunk.sha)


def load_index(refresh: bool = True) -> RagIndex:
    idx = RagIndex().load()
    if refresh:
        idx.refresh()
    return idx


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Design-document index")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--rebuild", action="store_true")
    g.add_argument("--refresh", action="store_true")
    g.add_argument("--stats", action="store_true")
    ap.add_argument("--list", action="store_true", help="list chunks")
    a = ap.parse_args()
    idx = RagIndex().load()
    if a.rebuild or a.refresh:
        print(idx.refresh(rebuild=a.rebuild))
    print(f"Index   : {idx.path}")
    print(f"Model   : {idx.embedding_model}")
    print(f"Docs    : {len(idx.files)}   Chunks: {len(idx.chunks)}   Vectors: {len(idx.vectors)}")
    for w in idx.warnings:
        print(f"⚠ {w}")
    if a.list:
        for c in idx.chunks:
            print(f"  {c.module:9s} {c.id:60s} L{c.lines[0]}-{c.lines[1]} ~{c.tokens}")
