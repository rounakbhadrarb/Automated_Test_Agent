# Automated Test Agent

An LLM-based agent that turns an Agile user story into review-ready Cucumber BDD tests (a
`.feature` file plus Java step definitions), optionally runs them, raises a GitHub pull
request and writes the result back to the story — all in one command.

It is designed to fit an **existing** test suite: before generating anything it indexes the
steps the suite already has, reuses them where the behaviour matches, and writes new Java only
for the steps that are genuinely new.

> Developed as part of an M.Tech (AI & ML) dissertation, BITS Pilani WILP.

The reference target is **[Demo_framework](https://github.com/rounakbhadrarb/Demo_framework)**,
a small Cucumber + REST Assured suite for the public [DummyJSON](https://dummyjson.com) API
(products, carts, auth, users). It carries everything the agent needs: demo stories, module
skill files and design documents.

---

## Pipeline

```
Story ID (STORY-101, GH-3, PROJ-42 ...)
      │
      ▼
 [1] Story intake          ← local JSON file / GitHub Issues / Jira / any tracker over MCP
 [2] Module classification ← keyword rules → LLM fallback
 [3] Target resolution     ← APPEND to an existing feature + StepDef, or CREATE new ones
 [4] Step catalogue        ← index of every existing @Given/@When/@Then (shared steps included)
 [5] Design-doc retrieval  ← RAG: hybrid BM25 + embedding search over docs/design/, top passages
                             labelled D1..Dn (skipped with --no-rag)
 [6] Scenario generation   ← LLM + module skill file + existing step wording + design context;
                             "# Sources: D1" comments rewritten to "# Source: <doc> › <section>"
 [7] Step generation       ← Java methods only for steps that no existing method matches
 [8] Validation            ← dedup, step coverage (Cucumber expressions + regex), brace
                             balance, story tags, unknown citations; one LLM self-repair pass
 [9] Write, verify, PR     ← files written in the target repo, optional --verify test run,
                             branch → commit → push → PR with story link and design sources
[10] Story write-back      ← comment / label / coverage field on the source story
```

The full design (HLD + LLD) is in [docs/DESIGN.md](docs/DESIGN.md).

---

## Quick start (demo)

```bash
mkdir demo && cd demo
git clone https://github.com/rounakbhadrarb/Automated_Test_Agent.git
git clone https://github.com/rounakbhadrarb/Demo_framework.git

cd Automated_Test_Agent
python3 agent.py --list                                   # stories from every enabled tracker
python3 agent.py --story STORY-101 --dry-run              # preview only
python3 agent.py --story STORY-101 --no-pr --verify       # write files + run the new scenarios

cd ../Demo_framework
./gradlew test -Dtags="@STORY-101"                        # run them again yourself
git checkout -q . && git clean -fdq && git clean -fqX -- '*.bak'   # reset
```

With no `agent_config.json` present the agent uses `agent_config.example.json`, which already
points to `../Demo_framework`. Copy it to `agent_config.json` to customise.

### Requirements

| Requirement | Details |
|-------------|---------|
| Python 3.10+ | The CLI and `core/` use the standard library only |
| Java 17 | To compile and run the target suite (`--verify`) |
| LLM access | GitHub Copilot by default — see *Switching the LLM* |
| `GITHUB_TOKEN` | Only for PRs and GitHub Issues write-back (scopes: `repo`) |
| `mcp` package | Only for `mcp_server.py` (`pip install -r requirements.txt`) |

---

## Command line

| Command | What it does |
|---------|--------------|
| `--list` | List stories from every enabled tracker (✅ = tests already generated) |
| `--story ID` | Run the pipeline for one story |
| `--auto [--limit N]` | Process open stories that have no test coverage yet |
| `--module NAME` | Skip classification and force a module |
| `--dry-run` | Generate and validate only — no files, PR or story update |
| `--no-pr` | Write files locally, do not raise a PR |
| `--no-story-update` | Do not write back to the story |
| `--verify` | Run the story's scenarios after writing (`verify.command`) and report pass/fail in the summary, PR body and story comment |
| `--no-rag` | Skip stage 5 — skill files only (the evaluation baseline) |
| `--rag-debug` | Print the retrieved passages and the exact DESIGN CONTEXT block sent to the LLM |
| `--json-out FILE` | Write the run result (files, validation, verification, RAG passages, metrics) as JSON |
| `--quiet` | Do not print the generated content |

---

## Configuration (`agent_config.json`)

Everything project-specific lives in one JSON file. Lookup order: `$AGENT_CONFIG` →
`./agent_config.json` → `~/.config/automated-test-agent/agent_config.json` →
`agent_config.example.json`. `paths.repo_root` is resolved relative to the config file; all
other paths are relative to `repo_root`.

| Section | Purpose |
|---------|---------|
| `paths` | Target repo, test source root, features root, `skills_dir`, `design_docs_dir` |
| `llm` | Provider and model (see below) |
| `trackers` | Where stories come from (see below) |
| `github` | Repo for pull requests and the token environment variable |
| `modules` | Per module: keywords, default feature/StepDef paths, Java package |
| `shared_modules` | Modules whose steps are visible to every module (e.g. `common`) |
| `step_style` | `cucumber-expressions` or `regex` |
| `stepdef_template` | Header, imports and constructor used when a new StepDef class is created |
| `verify` | Command run by `--verify` (`{story_id}` placeholder) and JUnit XML location |
| `rag` | Design-document retrieval: sources, chunking, retrieval weights, embedding model (optional) |

### Switching the LLM

Change one block — every LLM call in the agent goes through `core/llm.py`:

```json
"llm": { "provider": "copilot", "model": "gpt-4o", "temperature": 0.2 }
```

| `provider` | Credentials | Notes |
|------------|-------------|-------|
| `copilot` | `COPILOT_TOKEN`, else the token saved by the GitHub Copilot CLI login | Default |
| `github_models` | `GITHUB_TOKEN` | e.g. `"model": "openai/gpt-4o-mini"` |
| `openai` | `OPENAI_API_KEY` | |
| `gemini` | `GEMINI_API_KEY` | OpenAI-compatible endpoint |
| `ollama` | none | Local model, e.g. `"model": "llama3.1"` |
| `openai_compatible` | `LLM_API_KEY` (optional) | Set `base_url` |

Optional keys: `api_key_env`, `base_url`, `max_tokens`, `timeout`, `persona`.

### Story trackers

`trackers` is a list; the first entry whose `id_pattern` matches the story ID handles it, and
`--list` / `--auto` read all of them. Set `"enabled": false` to switch one off.

| `type` | Story ID | Covered when | Write-back |
|--------|----------|--------------|------------|
| `json` | `STORY-101` | `TestCoverage` field set | Updates the story in the JSON file |
| `github_issues` | `GH-3` / `#3` | Issue has `coverage_label` | Comment + label |
| `jira` | `SHOP-42` | Issue has `coverage_label` | Comment + label |
| `mcp` | any | `search.coverage_field` set | Optional `write_back` tool |

Acceptance criteria are read from an *Acceptance Criteria* section in the description
(bullets, numbered lists, checkboxes) or from a dedicated field.

**Moving to Jira** needs no code change — set `"enabled": true` on the `jira` entry, fill in
`base_url`, and export the credentials:

```bash
export JIRA_EMAIL=you@example.com JIRA_API_TOKEN=...      # Jira Cloud (Basic auth)
# or: "token_env": "JIRA_PAT" with no email_env           # Jira Data Center (Bearer PAT)
```

Optional: `fields.acceptance_criteria` (custom field ID), `jql`, and `search_path`
(`/rest/api/2/search/jql` on Jira Cloud, `/rest/api/2/search` on older servers).

### Skill files and design documents

* **Skill files** (`skills_dir`, one `<module>.md` per module) describe how tests are written:
  helpers, step wording, code examples. Shared-module skills are merged in automatically.
  See `skills/example.md` for a template.
* **Design documents** (`design_docs_dir`) describe what the system does: endpoints, fields,
  status codes, messages, decisions. They are the corpus of the RAG stage.

### Design-document RAG (stage 5)

```
docs/design/**/*.md ──chunk by heading──► chunks ──► BM25 index + embeddings (cached, incremental)
story title + each AC ──► queries ──► BM25 top-20 + cosine top-20 per query ──► RRF fusion
   ──► module filter, diversity, de-dup, token budget ──► top 6 passages [D1..D6] ──► prompts
```

* **Chunking** — one chunk per heading section (`#`–`###`); large tables are split by rows with
  the header repeated; tiny sections (< `min_tokens`) are merged into the next one. Each chunk
  keeps its document, heading breadcrumb and line range.
* **Index** — `cache/rag_index-<repo>-<hash>.json`. Every run refreshes it: only files whose
  SHA-256 changed are re-chunked and only new chunk texts are embedded. Changing the embedding
  model or the chunk settings triggers a rebuild automatically.
* **Module filter** — a document belongs to a module through `rag.module_map`, a front-matter
  `module:` line, or a file/folder name that matches a module (`carts/`, `auth-api.md`); other
  documents are shared and always eligible.
* **Embeddings** — `rag.embeddings.provider` (`copilot` default, `openai`, `github_models`,
  `ollama`, `openai_compatible`, or `none` for BM25 only). If the provider fails, the stage
  falls back to BM25 and the run continues.
* **Traceability** — cited passages become `# Source:` comments in the feature file, a
  *Design sources* section with line links in the PR body and a line in the story comment.

```bash
python3 -m core.rag.index --refresh --stats          # build / update the index
python3 -m core.rag.index --list                     # every chunk with module and line range
python3 -m core.rag.retriever "cart total" --module carts   # ad-hoc search
python3 agent.py --story STORY-107 --dry-run --rag-debug    # see what the LLM receives
```

`rag` settings (all optional — defaults shown in `core/config.py`):

```json
"rag": {
  "enabled": true,
  "sources": ["docs/design/**/*.md", "**/AGENTS.md"],
  "chunk":      { "target_tokens": 350, "max_tokens": 600, "overlap_tokens": 50, "min_tokens": 25 },
  "retrieval":  { "top_k": 6, "token_budget": 1800, "candidates": 20, "rrf_k": 60, "max_per_section": 2 },
  "embeddings": { "provider": "copilot", "model": "text-embedding-3-small" }
}
```

---

## MCP server

`mcp_server.py` exposes the agent to MCP clients (GitHub Copilot CLI, VS Code, Claude):
`list_stories`, `get_story_details`, `classify_story_module`, `generate_tests` (`use_rag`),
`search_design_docs`, `refresh_step_catalog`, `auto_discover`.

```json
{
  "mcpServers": {
    "automated-test-agent": {
      "command": "python3",
      "args": ["-u", "/path/to/Automated_Test_Agent/mcp_server.py"]
    }
  }
}
```

---

## Project layout

```
agent.py                  CLI and pipeline orchestration
mcp_server.py             MCP tool server
agent_config.example.json Demo configuration (targets ../Demo_framework)
core/
  config.py               configuration loader
  llm.py                  single LLM switch
  story_fetcher.py        trackers: json / github_issues / jira / mcp, write-back
  module_classifier.py    keyword + LLM module classification
  feature_resolver.py     APPEND vs CREATE target selection
  step_catalog.py         index of existing step definitions
  generator.py            prompt construction for scenarios, methods and imports
  validator.py            step matching, dedup and validation
  writer.py               feature/StepDef writers
  verifier.py             optional test run (--verify)
  pr_creator.py           branch, commit, push and pull request
  rag/
    chunker.py            heading-aware Markdown chunking
    bm25.py               tokenizer + BM25 Okapi
    embeddings.py         embedding client (uses the llm provider settings)
    index.py              cached, incremental index (CLI: --refresh / --rebuild / --stats / --list)
    retriever.py          multi-query hybrid retrieval, RRF, packing (CLI for ad-hoc queries)
    context.py            prompt block, citations, PR / story source lines
eval/
  dataset.json            12 stories with hand-labelled relevant design sections
  run_eval.py             retrieval ablation + skill-only vs skill+RAG generation runs
  results/<timestamp>/    runs.jsonl, summary.csv, report.md, logs
tests/                    unit tests for the RAG stage and import resolver (python3 -m unittest discover -s tests)
skills/example.md         skill file template
docs/DESIGN.md            high-level and low-level design
```

---

## Evaluation

```bash
python3 eval/run_eval.py --retrieval-only                         # retrieval ablation (seconds)
python3 eval/run_eval.py --configs skill_only,skill_rag --runs 3  # full A/B with --verify
```

Each generation run happens in a detached worktree of Demo_framework (`~/.cache/ata-eval/worktree`)
that is reset to the same commit first; nothing is pushed and the main checkout is untouched.
Results land in `eval/results/<timestamp>/` (`report.md`, `summary.csv`, `runs.jsonl`, logs).
`GITHUB_TOKEN` is needed for the two GitHub-issue stories.

**Final run** ([eval/results/20261218-final](eval/results/20261218-final/report.md) — 12 stories,
3 runs per config (72 agent runs), gpt-4o via Copilot, 23 design documents / 73 chunks). The
first pilot ([20261209-095402](eval/results/20261209-095402/report.md), 1 run) is kept for reference.

| Retrieval (hand-labelled gold) | P@3 | R@6 | MRR |
|---|---|---|---|
| BM25 only | 0.556 | 0.710 | 1.0 |
| Dense only | 0.695 | 0.847 | 1.0 |
| Hybrid (used) | 0.611 | 0.852 | 1.0 |

| Generation (mean ± std over 3 runs) | skill only | skill + RAG |
|---|---|---|
| Scenarios passing against the live API | 86 / 196 (43.9 % ± 2.7) | **136 / 193 (70.5 % ± 1.3)** |
| AC coverage (LLM judge) | 92.1 % | 96.4 % |
| First-pass validation | 63.9 % | 66.7 % |
| Compile success | 35 / 36 | 33 / 36 |
| Citation validity | — | 100 % (10.6 citations per story) |
| Prompt tokens / story | 3,765 | 6,130 |
| Time / story | 25.6 s | 25.9 s |

Without design context the model guesses endpoints and values (many scenarios hit non-existent
URLs and get an HTML error page). Remaining weaknesses:

* **Invented helpers** — every compile failure is GH-1, where the model writes `Given user 1 exists`
  steps that call a `helper` object the class does not have. Validation checks step coverage, not
  Java compilation, so only `--verify` catches it.
* **Format leaking from documents** — in STORY-109 the docs write endpoints as `GET /auth/products/1`;
  with RAG the model copies the verb into the step parameter, which the Java then uses as the path.

Runs 2–3 were added with `--start-run 2` after the Copilot API rate limit (HTTP 429) cut the first
attempt short; `core/llm.py` now backs off and retries on 429/502/503, and `--pause` spaces runs out.

---

## Roadmap

- [x] Pluggable trackers and LLM providers
- [x] Story write-back (stage 10) and optional verification run
- [x] Design-document RAG with citations in the feature file, PR body and story
- [x] Evaluation harness: retrieval ablation + skill-only vs skill + RAG A/B
- [x] Repeated runs (`--runs 3`)
- [x] Resolve project imports from the source tree instead of asking the LLM
- [ ] Compile-and-repair loop for generated Java (invented helpers)
- [ ] Check step parameters for leaked document formatting (e.g. `GET /path`)
- [ ] Reviewer edit-effort study for the final report
