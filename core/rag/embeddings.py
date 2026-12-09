#!/usr/bin/env python3
"""
embeddings.py — Text embeddings through the same providers as the chat LLM.

Configured in the "rag.embeddings" section of agent_config.json:

  "embeddings": { "provider": "copilot",       "model": "text-embedding-3-small" }
  "embeddings": { "provider": "github_models", "model": "openai/text-embedding-3-small" }
  "embeddings": { "provider": "openai",        "model": "text-embedding-3-small" }
  "embeddings": { "provider": "ollama",        "model": "nomic-embed-text" }
  "embeddings": { "provider": "none" }          # BM25-only retrieval

Every provider is called with the OpenAI-style /embeddings request.
"""
import math

from core import config, llm


def settings() -> dict:
    return config.rag()["embeddings"]


def enabled() -> bool:
    return settings().get("provider", "none") not in ("none", "", None)


def model_id() -> str:
    s = settings()
    return f"{s.get('provider')}/{s.get('model', '')}" if enabled() else "none"


def normalize(v: list) -> list:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def embed(texts: list) -> list:
    """Return one L2-normalised vector per text (same order). Raises on provider errors."""
    if not texts:
        return []
    cfg = settings()
    s = llm.settings(cfg, endpoint="embeddings")
    batch = int(cfg.get("batch_size", 64))
    out = []
    for i in range(0, len(texts), batch):
        part = texts[i:i + batch]
        reply = llm.post_json(s, {"model": s["model"], "input": part})
        data = sorted(reply.get("data", []), key=lambda d: d.get("index", 0))
        if len(data) != len(part):
            raise RuntimeError(f"Embedding reply has {len(data)} vectors for {len(part)} inputs")
        out += [normalize(d["embedding"]) for d in data]
    return out


def cosine(a: list, b: list) -> float:
    """Both vectors are normalised, so the dot product is the cosine similarity."""
    return sum(x * y for x, y in zip(a, b))
