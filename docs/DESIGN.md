# Automated Test Agent — High-Level and Low-Level Design

| | |
|---|---|
| Project | Automated Test Agent: a retrieval-augmented, LLM-driven agent for generating BDD tests from user stories |
| Author | Rounak Bhadra (2024AC05102), M.Tech AI & ML, BITS Pilani WILP |
| Version | 1.1 — RAG stage (stage 5) and evaluation harness implemented, December 2026 |
| Status | All ten stages implemented (`core/rag/`, `eval/`); pilot evaluation recorded in `eval/results/` |

---

# Part A — High-Level Design (HLD)

## A1. Problem and goal

Turning a user story into automated BDD tests is repetitive work: read the story, pick the right
test module, find existing steps that can be reused, write Gherkin scenarios and the Java glue, and
raise a pull request. The agent automates this flow end to end and keeps a human reviewer in the
loop through the pull request.

The current agent grounds the LLM only in a hand-written **skill file** per module (how tests are
written: helpers, code style, sample steps). Measurements on the demo project show that this is not
enough: when a story touches an endpoint, field or error message that the skill file does not
mention, the model guesses and the scenarios fail (14 of 29 scenarios passed in the skill-only
baseline). These facts already exist in the project's **design documents**. The goal of this phase
is a Retrieval-Augmented Generation (RAG) stage that finds the relevant design passages for each
story and gives them to the model with source citations.

## A2. Context

```
                 ┌──────────────────────┐
  QA engineer ──►│  CLI (agent.py)      │◄── MCP client (Copilot CLI / VS Code / Claude)
                 │  MCP server          │        via mcp_server.py
                 └─────────┬────────────┘
                           │
                 ┌─────────▼────────────┐        ┌─────────────────────────────┐
                 │  Automated Test      │───────►│ Story trackers              │
                 │  Agent pipeline      │◄───────│ JSON file · GitHub Issues · │
                 │  (10 stages)         │        │ Jira · any tracker over MCP │
                 └──┬──────┬──────┬─────┘        └─────────────────────────────┘
                    │      │      │
     LLM chat +     │      │      │  read / write files, run tests
     embeddings     │      │      ▼
   ┌────────────────▼┐     │   ┌───────────────────────────────┐
   │ LLM provider    │     │   │ Target test repository         │
   │ Copilot · GitHub│     │   │ (Demo_framework)               │
   │ Models · OpenAI │     │   │ features · StepDefs · skills · │
   │ Gemini · Ollama │     │   │ docs/design (RAG corpus)       │
   └─────────────────┘     │   └───────────────────────────────┘
                           ▼
                 ┌──────────────────────┐
                 │ GitHub: branch, PR   │
                 └──────────────────────┘
```

## A3. Pipeline

| # | Stage | Purpose | Status |
|---|-------|---------|--------|
| 1 | Story intake | Fetch title, description, acceptance criteria (ACs) from the tracker chosen by story-ID pattern | Done |
| 2 | Module classification | Keyword scoring (title weighted), LLM fallback | Done |
| 3 | Target resolution | APPEND to existing feature/StepDef or CREATE new ones | Done |
| 4 | Step catalogue | Index every existing `@Given/@When/@Then` for reuse and duplicate checks | Done |
| **5** | **Design-context retrieval (RAG)** | **Hybrid BM25 + dense retrieval over design docs, filtered by module, fused with RRF, packed into a token budget with citations** | **This design** |
| 6 | Scenario generation | LLM writes Gherkin from story + skill + **design context** + existing steps | Done (prompt extended) |
| 7 | Step generation | LLM writes Java only for unmatched steps, with **design context** | Done (prompt extended) |
| 8 | Validation | Dedup, step coverage, brace balance, tags; one self-repair pass | Done |
| 9 | Write, verify, PR | Write files; optional compile-and-run gate (`--verify`); branch, commit, PR with **design sources** | Done (PR body extended) |
| 10 | Story write-back | Comment / label / field with PR link, scenarios, verification and **design sources** | Done (comment extended) |

The stage numbering matches Table 1 of the outline report.

## A4. Key design decisions

| Decision | Choice | Reason |
|----------|--------|--------|
| Retrieval method | Hybrid: BM25 + dense embeddings, merged with Reciprocal Rank Fusion (RRF) | BM25 is strong on exact tokens such as `/carts/user/{id}`, `refreshToken`, `404`; embeddings catch paraphrases ("look up customers" ↔ "search users"). RRF needs no score calibration. |
| Chunking | Structure-aware: split on Markdown headings, keep tables and code blocks whole, split large tables by row with the header repeated, small overlap between text chunks | Design docs put one fact per table row or section; breaking them mid-row loses meaning. |
| Query | Multi-query: one query for title + description, one per acceptance criterion, all fused | Each AC usually needs a different fact (endpoint, error message). One long query blurs them. |
| Module filter | Keep chunks of the classified module, shared modules and global documents | Avoids, for example, product facts leaking into a carts story. |
| Embeddings | Pluggable provider, default Copilot `text-embedding-3-small`; BM25-only fallback when no embedding provider is reachable | Same switch style as the chat LLM; the stage never blocks the pipeline. |
| Vector store | Local JSON index file, pure-Python cosine similarity | The corpus is hundreds of chunks, not millions; no new dependency, easy to inspect. |
| Index refresh | Incremental by file SHA-256; only changed chunks are re-embedded | Fast runs; the index follows version control. |
| Precedence | Design context decides *what the system does* (endpoints, fields, codes, messages); skill file decides *how tests are written* (helpers, style) | Clear rule for the model when the two disagree. |
| Traceability | Passages labelled `[D1]…[Dn]`; the model cites them in a `# Sources:` comment per scenario; citations go to the PR and the story | Reviewer can check every fact against its source. |
| Failure policy | Any RAG error → warning and continue without design context | Retrieval improves quality but must not reduce availability. |

## A5. Non-functional requirements

* **No new mandatory dependencies.** The agent core stays standard-library Python.
* **Latency.** Retrieval adds under 3 s per story with a warm index (one embedding call per query batch).
* **Cost.** Re-embedding only changed chunks; query embeddings batched into one call.
* **Security.** Tokens only from environment variables or the provider's CLI login; never stored in the index, logs or repositories.
* **Reproducibility.** Index content, retrieved passages and prompts can be dumped with `--rag-debug` for the dissertation evidence.

---

# Part B — Low-Level Design (LLD)

## B1. Code layout

```
core/
  rag/                         NEW
    __init__.py                public API: build_context(story, module) -> DesignContext
    chunker.py                 Markdown → sections → chunks (+ line ranges, metadata)
    bm25.py                    tokenizer + BM25 Okapi index
    embeddings.py              embedding providers (copilot, github_models, openai, gemini, ollama, compatible)
    index.py                   RagIndex: build / incremental refresh / load / save
    retriever.py               multi-query hybrid retrieval, module filter, RRF, packing
    context.py                 prompt block, citation parsing, PR / story source lists
  generator.py                 CHANGED: optional design_context in scenario and Java prompts
  pr_creator.py                CHANGED: "Design sources" section
  story_fetcher.py             CHANGED: sources line in coverage comment
agent.py                       CHANGED: stage 5, --rag / --no-rag / --rag-debug, renumbered stages
mcp_server.py                  CHANGED: new tool search_design_docs
eval/                          NEW (evaluation harness, section B9)
cache/                         NEW, git-ignored: rag_index.json
```

## B2. Configuration

```json
"rag": {
  "enabled": true,
  "sources": ["docs/design/**/*.md", "**/AGENTS.md"],
  "exclude": ["build/**", ".gradle/**"],
  "module_map": { "docs/design/00-overview.md": "*" },
  "chunk": { "target_tokens": 350, "max_tokens": 600, "overlap_tokens": 50, "min_tokens": 25 },
  "retrieval": { "candidates": 20, "rrf_k": 60, "top_k": 6, "token_budget": 1800,
                 "max_per_section": 2, "dense_weight": 1.0, "bm25_weight": 1.0 },
  "embeddings": { "provider": "copilot", "model": "text-embedding-3-small", "batch_size": 64 }
}
```

* Paths are relative to `paths.repo_root`. `rag.enabled=false` or `--no-rag` gives the skill-only baseline.
* `embeddings.provider: "none"` forces BM25-only.
* Module assignment of a document, first match wins: `module_map` entry → `module:` front-matter line →
  file name or folder contains a configured module name (`carts-api.md` → `carts`) → `"*"` (global).

## B3. Data structures

```python
@dataclass
class Chunk:
    id: str            # "docs/design/carts-api.md#operations#2"
    doc: str           # repo-relative path
    section: str       # "Carts API › Operations"  (heading breadcrumb)
    module: str        # "carts" | "*"
    text: str          # chunk text, prefixed by the breadcrumb when indexed
    lines: tuple       # (start, end) 1-based, for GitHub links
    sha: str           # sha256 of text — embedding cache key
    tokens: int        # len(text) / 4 estimate

@dataclass
class Passage:         # a retrieved chunk
    label: str         # "D1"
    chunk: Chunk
    score: float       # fused RRF score
    hits: list[str]    # which queries / retrievers found it (debug + evaluation)

@dataclass
class DesignContext:
    passages: list[Passage]
    prompt_block: str  # text inserted into prompts ("" when empty)
    mode: str          # "hybrid" | "bm25" | "off"
    warnings: list[str]
```

Index file `cache/rag_index.json`:

```json
{ "version": 1, "repo_root": "...", "embedding_model": "copilot/text-embedding-3-small",
  "files":  { "docs/design/carts-api.md": "<sha256 of file>" },
  "chunks": [ { "id": "...", "doc": "...", "section": "...", "module": "carts",
                "text": "...", "lines": [15, 22], "sha": "...", "tokens": 210 } ],
  "vectors": { "<chunk sha>": [0.0123, ...] } }
```

The BM25 statistics are rebuilt in memory on load (cheap) instead of being stored.

## B4. Chunking algorithm (`chunker.py`)

1. Read the file and strip an optional front-matter block (`module:` is read from it).
2. Walk lines and build **sections** at headings `#`–`###`; each section keeps its heading breadcrumb
   and line range. Fenced code blocks are tracked so that `#` inside code is not a heading.
3. Inside a section, split into **blocks**: paragraph, list, table, code fence.
4. Pack blocks into chunks up to `target_tokens`:
   * a block that fits is never split;
   * a table larger than `max_tokens` is split by rows; every part repeats the header and separator rows;
   * a paragraph larger than `max_tokens` is split on sentence boundaries;
   * consecutive text chunks of the same section overlap by `overlap_tokens` (taken from whole sentences);
     table and code chunks do not overlap.
5. Each chunk's indexed text is `"<doc title> › <section breadcrumb>\n<text>"`, so the heading words
   take part in matching.
6. A section shorter than `min_tokens` (e.g. an "Owner / Status" line or a one-sentence "Purpose")
   that has no table or code is not emitted on its own: its text is carried into the first chunk of
   the next section, which keeps that section's heading. This avoids tiny chunks that match many
   queries on heading words alone. The last section of a file is always emitted.

## B5. Indexing (`index.py`)

```
refresh():
  files = glob(sources) − exclude
  for file in files:
      if sha256(file) == manifest[file]: keep its chunks
      else: re-chunk the file
  drop chunks of deleted files
  missing = {c.sha for c in chunks} − vectors.keys()
  vectors += embed(missing texts) in batches        # skipped when provider == none / fails
  drop vectors no longer referenced
  if embedding_model changed: re-embed everything
  if chunk settings changed: re-chunk every file   # vectors are still reused by chunk SHA
  save()
```

* `python3 -m core.rag.index --rebuild | --refresh | --stats` for manual control.
* Stage 5 calls `refresh()` automatically, so edited design docs are picked up on the next run.

## B6. Retrieval (`retriever.py`)

**Tokenizer (BM25).** Lower-case; split on characters other than letters, digits, `_`, `{`, `}`;
additionally emit the parts of camelCase and of paths (`/carts/user/{userId}` → `carts`, `user`,
`userid`, `{userid}`); drop a short English stop-word list; light suffix stripping
(`carts`→`cart`, `deleted`→`delet`). HTTP status codes are kept as tokens.

**BM25 Okapi** with `k1 = 1.5`, `b = 0.75`:

  score(q, d) = Σ_t IDF(t) · f(t,d)·(k1+1) / ( f(t,d) + k1·(1 − b + b·|d|/avgdl) ),
  IDF(t) = ln( (N − n_t + 0.5)/(n_t + 0.5) + 1 )

**Dense.** Cosine similarity between the query embedding and each chunk vector.

**Algorithm.**

```
queries = [title + first 300 chars of description] + [each acceptance criterion]
candidates = chunks where module ∈ {story module} ∪ shared_modules ∪ {"*"}
ranked_lists = []
for q in queries:                                     # query embeddings fetched in one batch
    ranked_lists += [ bm25.top(q, candidates, N=20), dense.top(q, candidates, N=20) ]
fused[c] = Σ_lists  w_list / (rrf_k + rank_list(c))   # Reciprocal Rank Fusion, rrf_k = 60
order by fused score
apply max_per_section (diversity), drop near-duplicates (same doc, overlapping lines)
pack greedily while Σ tokens ≤ token_budget, at most top_k passages
re-order packed passages by (doc, line) so that related rows read naturally
label D1..Dn
```

Multi-query fusion means a chunk that answers several ACs ranks high, and every AC gets at least a
chance to contribute its best passage.

## B7. Prompt assembly and citations (`context.py`, `generator.py`)

Block added to both the scenario prompt (stage 6) and the Java prompt (stage 7):

```
## DESIGN CONTEXT (retrieved from the project's design documents)
[D1] docs/design/carts-api.md › Operations (lines 18–18)
| Carts of a user | `GET /carts/user/{userId}` | 200 | ... Unknown user → 404 `User with id '{userId}' not found` |
[D2] ...
```

Additional rules in the prompts:

* Endpoints, request fields, response fields, status codes and messages must come from the story,
  the ACs or the DESIGN CONTEXT. When the DESIGN CONTEXT and the skill file disagree on such a fact,
  the DESIGN CONTEXT wins; the skill file still defines code style, helpers and step wording.
* Gherkin only: put a comment `# Sources: D1, D3` directly above each scenario that relies on design facts.
* If a needed fact is in none of these sources, do not invent it — write a narrower scenario instead.

**Citation handling.** After generation, `# Sources:` comments are parsed; labels that were not
provided are reported as a validation warning (hallucinated citation). The comments are rewritten
into stable references (`# Source: docs/design/carts-api.md › Operations`) before the feature file is
written, so the committed file stays meaningful without the `D` labels.

**PR body** gets a *Design sources* section: one line per cited passage with a GitHub link to the
exact lines (`https://github.com/<repo>/blob/<base>/<doc>#L<start>-L<end>`). **Story write-back**
adds a `Design sources:` line. Both satisfy the traceability objective of the outline.

## B8. Agent integration and interfaces

* `agent.py` stage 5:
  ```
  [5/10] Retrieving design context...
    Index   : 42 chunks from 6 documents (hybrid, refreshed 1 file)
    D1 0.048 docs/design/carts-api.md › Operations
    ...
  ```
* CLI: `--no-rag` (skill-only run), `--rag-debug` (print passages and the full prompt block),
  `--rag-only` is **not** offered (skill files stay mandatory).
* Result dict gains `design_sources` and `rag` (mode, passages, timing) for the evaluation harness.
* MCP: new tool `search_design_docs(query, module=None, k=5)` that returns passages with sources;
  `generate_tests` gains `use_rag: bool = True`.

## B9. Evaluation harness (`eval/`)

**Corpus.** `Demo_framework/docs/design/` holds 23 documents (73 chunks): the four module API
documents and the overview, eight deeper documents per module (catalogue query options, product
detail contract, cart lifecycle, user relations and filters, user administration, protected
resources), three ADRs, non-functional requirements, a glossary, a testing strategy, release
notes, and five documents for resources that are out of test scope (posts, comments, todos,
recipes, quotes). The out-of-scope documents act as realistic distractors. Every fact was checked
against the live DummyJSON API.

**Dataset** `eval/dataset.json`: 12 stories across products, carts, auth and users — the 6
existing ones (STORY-101…104, GH-1, GH-2) plus STORY-105…110, whose acceptance criteria rely on
facts that appear only in the design documents, not in the skill files. For each story the
relevant sections are labelled by hand as `<doc>#<heading slug>`; a retrieved chunk is relevant
when its id starts with one of them.

**Runs.** `python3 eval/run_eval.py --configs skill_only,skill_rag --runs 3`:

* every run uses one detached `git worktree` of Demo_framework that is reset (`reset --hard`,
  `clean -fd`) to the same base commit first, so runs share no state and nothing is pushed;
  ignored build outputs are kept only to speed up Gradle;
* the agent is pointed at the worktree with `AGENT_REPO_ROOT` and run with
  `--no-pr --no-story-update --verify --json-out`; temperature as configured;
* configs alternate per story so that API or model drift affects both equally;
* raw results go to `eval/results/<timestamp>/runs.jsonl` (plus `retrieval.jsonl` and per-run
  logs), a summary to `summary.csv` and `report.md`; `--retrieval-only`, `--stories`,
  `--no-judge` and `--report DIR` support partial runs.

**Retrieval metrics** (no LLM generation needed, also run as an ablation BM25-only / dense-only / hybrid):

| Metric | Definition |
|--------|-----------|
| Precision@k | relevant passages in the top k ÷ k |
| Recall@k | relevant sections found in the top k ÷ all labelled relevant sections |
| MRR | mean of 1 ÷ rank of the first relevant passage |

**Generation metrics** (skill-only vs skill + RAG):

| Metric | Definition |
|--------|-----------|
| Scenario pass rate | scenarios passing against the live API ÷ scenarios generated (`--verify`) |
| Compile success | runs whose generated code compiles |
| First-pass validation | runs that validate without the self-repair pass |
| Hallucinated steps | steps without a Java method before repair |
| Step-reuse ratio | Gherkin steps matched by existing methods ÷ all steps |
| AC coverage | ACs addressed by at least one scenario (LLM-as-judge with a fixed rubric — the AC's action is performed **and** its expected status/value/message is checked — spot-checked by hand) |
| Citation validity | cited labels that were actually provided ÷ all citations |
| Time and tokens per story | wall-clock and prompt size |

Reviewer edit effort (lines changed before a PR is approved) is measured manually on a subset.

## B10. Error handling

| Situation | Behaviour |
|-----------|-----------|
| No design documents found | Stage 5 reports "no corpus", continues without context |
| Embedding provider unreachable or returns an error | Warning, BM25-only for this run; vectors are fetched next time |
| Index file missing or corrupt / version changed | Rebuild automatically |
| Embedding model changed in config | Re-embed all chunks |
| Retrieval returns nothing above zero score | Empty context, prompt unchanged |
| Model cites unknown `D` labels | Validation warning; reference removed |

## B11. Testing of the RAG stage

* Unit checks (`python3 -m unittest discover -s tests`): chunker (headings, code fences, table split
  with repeated header, overlap), tokenizer, BM25 ranking on a toy corpus, RRF fusion, token-budget
  packing, module filter, incremental refresh (only the changed file is re-chunked and re-embedded),
  citation parsing and rewriting. Embedding calls are mocked.
* Integration: `--rag-debug` on each demo story, checking that the expected design section appears in
  the top passages; full runs with `--verify`.

## B12. Delivery plan (fits the outline timeline: RAG 23 Nov – 20 Dec 2026, evaluation Feb 2027)

| Step | Work |
|------|------|
| 1 | `chunker.py`, `bm25.py`, unit tests |
| 2 | `embeddings.py`, `index.py` with incremental refresh |
| 3 | `retriever.py` (multi-query, filter, RRF, packing), `--rag-debug` |
| 4 | Prompt integration, citations, PR / story sources, MCP tool |
| 5 | Evaluation dataset (12 stories + labels) and `eval/run_eval.py` |
| 6 | Baseline vs RAG runs, report for the mid-semester / final report |
