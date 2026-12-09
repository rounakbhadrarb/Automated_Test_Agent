"""
core.rag — Retrieval-Augmented Generation over the target project's design documents.

Stage 5 of the agent calls build_context(); the result is added to the generation prompts and
its sources are reported in the PR and on the story. Any failure only produces a warning: the
agent then continues with the skill files alone.
"""
import time

from core import config
from core.rag.context import DesignContext


def build_context(title: str, description: str = "", acs: list = None, module: str = None,
                  mode: str = "hybrid") -> DesignContext:
    ctx = DesignContext()
    if not config.rag().get("enabled", True):
        ctx.warnings.append("RAG disabled in config")
        return ctx
    started = time.time()
    try:
        from core.rag.index import load_index
        from core.rag.retriever import retrieve, story_queries
        idx = load_index(refresh=True)
        ctx.warnings += idx.warnings
        ctx.stats = {"index": dict(idx.stats), "index_path": str(idx.path)}
        if not idx.chunks:
            ctx.warnings.append("No design documents found (rag.sources) — continuing without context")
            return ctx
        queries = story_queries(title, description, acs)
        ctx.passages, ctx.mode = retrieve(idx, queries, module, mode, warnings=ctx.warnings)
        ctx.stats["queries"] = len(queries)
    except Exception as e:
        ctx.passages, ctx.mode = [], "off"
        ctx.warnings.append(f"RAG failed ({type(e).__name__}: {str(e)[:160]}) — continuing without context")
    ctx.stats["seconds"] = round(time.time() - started, 2)
    ctx.stats["tokens"] = sum(p.chunk.tokens for p in ctx.passages)
    return ctx
