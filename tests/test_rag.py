"""Unit tests for the RAG stage (python3 -m unittest discover -s tests). Embeddings are mocked."""
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import config  # noqa: E402
from core.rag import bm25, chunker, context, embeddings, retriever  # noqa: E402
from core.rag import index as rag_index  # noqa: E402

CARTS_DOC = """# Carts API

## Purpose
Stores what a shopper intends to buy.

## Endpoints

| Operation | Method & path | Success | Failure |
|-----------|---------------|---------|---------|
| Get cart | `GET /carts/{id}` | 200 | Unknown id → 404 `Cart with id '{id}' not found` |
| Carts of a user | `GET /carts/user/{userId}` | 200 | Unknown user → 404 `User with id '{userId}' not found` |
| Delete cart | `DELETE /carts/{id}` | 200 | Response has `isDeleted: true` |
"""

PRODUCTS_DOC = """---
module: products
---
# Catalogue

## Search
Search matches the title and the category. No match answers 200 with an empty list.

```bash
# not a heading
curl /products/search?q=phone
```
"""

OVERVIEW_DOC = """# Overview

## Errors
Errors are JSON objects with a single message field.
"""


def fake_vector(text: str) -> list:
    """Deterministic bag-of-words vector over a tiny vocabulary (stands in for a real model)."""
    vocab = ["cart", "user", "product", "search", "delet", "error", "message", "purpos", "categor"]
    toks = bm25.tokenize(text)
    return embeddings.normalize([float(sum(t.startswith(v) for t in toks)) + 0.01 for v in vocab])


class TempProject(unittest.TestCase):
    """Creates a throw-away repo with design docs and a config pointing at it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        design = self.tmp / "repo" / "docs" / "design"
        design.mkdir(parents=True)
        (design / "carts-api.md").write_text(CARTS_DOC)
        (design / "catalogue.md").write_text(PRODUCTS_DOC)
        (design / "00-overview.md").write_text(OVERVIEW_DOC)
        cfg = {
            "paths": {"repo_root": "repo", "design_docs_dir": "docs/design"},
            "modules": {"carts": {}, "products": {}, "users": {}},
            "shared_modules": [],
            "rag": {"index_file": str(self.tmp / "cache" / "idx.json"),
                    "embeddings": {"provider": "copilot", "model": "fake"}},
        }
        (self.tmp / "agent_config.json").write_text(json.dumps(cfg))
        self.env = mock.patch.dict(os.environ, {"AGENT_CONFIG": str(self.tmp / "agent_config.json")})
        self.env.start()
        os.environ.pop("AGENT_REPO_ROOT", None)
        config.config_file.cache_clear()
        config.load.cache_clear()
        self.embed_calls = []

        def fake_embed(texts):
            self.embed_calls.append(list(texts))
            return [fake_vector(t) for t in texts]
        self.embed_patch = mock.patch.object(embeddings, "embed", side_effect=fake_embed)
        self.embed_patch.start()

    def tearDown(self):
        self.embed_patch.stop()
        self.env.stop()
        config.config_file.cache_clear()
        config.load.cache_clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


class ChunkerTests(unittest.TestCase):
    def test_sections_breadcrumbs_and_lines(self):
        chunks = chunker.chunk_markdown(CARTS_DOC, "docs/design/carts-api.md", module="carts", min_tokens=0)
        self.assertEqual([c.section for c in chunks], ["Carts API › Purpose", "Carts API › Endpoints"])
        table = chunks[1]
        self.assertEqual(table.kind, "table")
        self.assertEqual(table.lines, (8, 12))
        self.assertTrue(table.indexed_text().startswith("Carts API › Endpoints\n"))

    def test_front_matter_module_and_code_fence(self):
        chunks = chunker.chunk_markdown(PRODUCTS_DOC, "catalogue.md", module="*")
        self.assertTrue(all(c.module == "products" for c in chunks))
        self.assertFalse(any("not a heading" in c.section for c in chunks))
        self.assertTrue(any("curl /products/search" in c.text for c in chunks))
        self.assertEqual(chunks[0].lines[0], 7)        # line numbers count the front matter

    def test_tiny_section_is_merged_into_the_next(self):
        doc = "# Title\n\nOwner: team\n\n## Rules\nThe first real rule of the design is written here in full.\n"
        chunks = chunker.chunk_markdown(doc, "t.md")
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0].section, "Title › Rules")
        self.assertTrue(chunks[0].text.startswith("Owner: team"))
        self.assertEqual(chunks[0].lines, (3, 6))

    def test_large_table_split_repeats_header(self):
        rows = "\n".join(f"| op{i} | `GET /thing/{i}` | 200 | some long description number {i} |" for i in range(60))
        doc = f"# T\n\n## Ops\n| Op | Path | Code | Notes |\n|----|------|------|-------|\n{rows}\n"
        chunks = chunker.chunk_markdown(doc, "t.md", target_tokens=200, max_tokens=300)
        self.assertGreater(len(chunks), 1)
        for c in chunks:
            self.assertTrue(c.text.startswith("| Op | Path | Code | Notes |\n|----|"))
            self.assertLessEqual(c.tokens, 320)
        self.assertEqual(sum(c.text.count("| op") for c in chunks), 60)

    def test_text_chunks_overlap(self):
        para = " ".join(f"Sentence number {i} explains a rule." for i in range(80))
        chunks = chunker.chunk_markdown(f"# D\n\n## S\n{para}\n\n{para}\n", "d.md",
                                        target_tokens=200, max_tokens=250, overlap_tokens=30)
        self.assertGreater(len(chunks), 2)
        tail = chunks[0].text.split(". ")[-1].strip(".")
        self.assertIn(tail, chunks[1].text)


class Bm25Tests(unittest.TestCase):
    def test_tokenizer_paths_camelcase_codes(self):
        toks = bm25.tokenize("GET /carts/user/{userId} returns 404 isDeleted")
        for t in ("cart", "user", "{userid}", "userid", "id", "404", "delet"):
            self.assertIn(t, toks)
        self.assertNotIn("the", bm25.tokenize("the cart"))

    def test_ranking(self):
        docs = [bm25.tokenize(t) for t in ("carts of a user", "product search by title", "delete a cart")]
        ranker = bm25.BM25(docs)
        top = ranker.top(bm25.tokenize("user carts"))
        self.assertEqual(top[0][0], 0)
        self.assertEqual([i for i, _ in ranker.top(bm25.tokenize("search"))], [1])


class FusionAndPackingTests(unittest.TestCase):
    def test_rrf_rewards_agreement(self):
        fused = retriever.rrf_fuse([("a", 1.0, [1, 2, 3]), ("b", 1.0, [2, 1, 4])], k=60)
        self.assertAlmostEqual(fused[1][0], fused[2][0])
        self.assertGreater(fused[1][0], fused[3][0])
        self.assertEqual(fused[4][1], ["b#3"])

    def test_select_budget_diversity_overlap(self):
        mk = lambda i, doc, sec, lines, tok: chunker.Chunk(id=str(i), doc=doc, section=sec, module="*",
                                                          text="x" * tok * 4, lines=lines)
        chunks = [mk(0, "a.md", "S1", (1, 5), 100), mk(1, "a.md", "S1", (6, 9), 100), mk(2, "a.md", "S1", (10, 12), 100),
                  mk(3, "a.md", "S2", (4, 7), 100), mk(4, "b.md", "S3", (1, 2), 500), mk(5, "b.md", "S4", (3, 4), 50)]
        idx = mock.Mock(chunks=chunks)
        fused = {i: (1.0 - i * 0.1, []) for i in range(6)}
        out = retriever.select(idx, fused, top_k=4, token_budget=400, max_per_section=2)
        ids = [p.chunk.id for p in out]
        self.assertNotIn("2", ids)          # third chunk of S1 (max_per_section)
        self.assertNotIn("3", ids)          # overlaps chunk 0's lines
        self.assertNotIn("4", ids)          # does not fit the budget
        self.assertEqual(ids, ["0", "1", "5"])
        self.assertEqual([p.label for p in out], ["D1", "D2", "D3"])


class IndexAndRetrievalTests(TempProject):
    def test_module_assignment(self):
        self.assertEqual(rag_index.module_for("docs/design/carts-api.md"), "carts")
        self.assertEqual(rag_index.module_for("docs/design/00-overview.md"), "*")

    def test_incremental_refresh(self):
        idx = rag_index.RagIndex().load()
        stats = idx.refresh()
        self.assertEqual(stats["changed_files"], 3)
        first = sum(len(c) for c in self.embed_calls)
        self.assertEqual(first, len(idx.chunks))
        self.assertTrue(idx.path.exists())

        idx2 = rag_index.RagIndex().load()
        self.assertEqual(idx2.refresh()["changed_files"], 0)
        self.assertEqual(sum(len(c) for c in self.embed_calls), first)     # nothing re-embedded

        doc = config.repo_root() / "docs/design/00-overview.md"
        doc.write_text(OVERVIEW_DOC + "\n## Paging\nUse limit and skip.\n")
        stats = rag_index.RagIndex().load().refresh()
        self.assertEqual(stats["changed_files"], 1)
        self.assertEqual(stats["embedded_chunks"], 1)                     # only the new section

        with mock.patch.dict(config.RAG_DEFAULTS["chunk"], {"min_tokens": 0}):   # chunking change → re-chunk all
            stats = rag_index.RagIndex().load().refresh()
        self.assertEqual(stats["changed_files"], 3)
        # Purpose/Endpoints and Errors/Paging are no longer merged → 4 new texts; the rest reuse their vectors
        self.assertEqual(stats["embedded_chunks"], 4)

    def test_embedding_failure_falls_back_to_bm25(self):
        self.embed_patch.stop()
        with mock.patch.object(embeddings, "embed", side_effect=RuntimeError("offline")):
            idx = rag_index.RagIndex().load()
            idx.refresh()
            self.assertTrue(any("BM25 only" in w for w in idx.warnings))
            passages, mode = retriever.retrieve(idx, ["carts of a user"], "carts")
        self.embed_patch.start()
        self.assertEqual(mode, "bm25")
        self.assertTrue(passages)

    def test_hybrid_retrieval_with_module_filter(self):
        idx = rag_index.load_index()
        passages, mode = retriever.retrieve(idx, ["carts of a user", "unknown user gives 404"], "carts")
        self.assertEqual(mode, "hybrid")
        docs = {p.chunk.doc for p in passages}
        self.assertNotIn("docs/design/catalogue.md", docs)                 # other module filtered out
        best = max(passages, key=lambda p: p.score)
        self.assertEqual(best.chunk.section, "Carts API › Endpoints")

    def test_build_context_and_citations(self):
        from core import rag
        ctx = rag.build_context("Manage carts", "", ["Carts of a user are listed"], "carts")
        self.assertTrue(ctx.passages)
        self.assertIn("## DESIGN CONTEXT", ctx.prompt_block)
        label = next(p.label for p in ctx.passages if p.chunk.section.endswith("Endpoints"))
        gherkin = f"  # Sources: {label}, D9\n  @GH-1\n  Scenario: x\n    When y"
        out, warnings = ctx.apply_citations(gherkin)
        self.assertIn("  # Source: docs/design/carts-api.md › Endpoints", out)
        self.assertNotIn("D9", out)
        self.assertEqual(warnings, ["Unknown design citation D9 removed"])
        self.assertEqual(ctx.citation_stats(gherkin), {"citations": 2, "valid": 1, "validity": 0.5})
        self.assertEqual([s["section"] for s in ctx.sources()], ["Endpoints"])

    def test_disabled_or_no_corpus(self):
        from core import rag
        shutil.rmtree(config.repo_root() / "docs")
        ctx = rag.build_context("anything", module="carts")
        self.assertEqual(ctx.prompt_block, "")
        self.assertTrue(any("No design documents" in w for w in ctx.warnings))


class LinkTests(unittest.TestCase):
    def test_github_links(self):
        src = {"doc": "docs/design/carts-api.md", "lines": [15, 21], "section": "Endpoints"}
        self.assertEqual(context.github_link("o/r", "main", src),
                         "https://github.com/o/r/blob/main/docs/design/carts-api.md?plain=1#L15-L21")
        self.assertIn("### Design sources", context.pr_section([src], "o/r", "main"))
        self.assertEqual(context.story_line([src]), "Design sources: docs/design/carts-api.md › Endpoints")


if __name__ == "__main__":
    unittest.main()
