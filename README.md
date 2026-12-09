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
 [5] Scenario generation   ← LLM + module skill file + existing step wording
 [6] Step generation       ← Java methods only for steps that no existing method matches
 [7] Validation            ← dedup, step coverage (Cucumber expressions + regex), brace
                             balance, story tags; one LLM self-repair pass for uncovered steps
 [8] Write                 ← files written in the target repo (+ optional --verify test run)
 [9] Pull request          ← branch → commit → push → PR with story link and run command
[10] Story write-back      ← comment / label / coverage field on the source story
```

**Planned (dissertation future work):** a design-document RAG stage before scenario generation
that retrieves relevant passages from `docs/design/` (endpoints, field names, status codes,
error messages) and adds them, with citations, to the prompt next to the skill file.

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
  status codes, messages. They are the corpus for the planned RAG stage.

---

## MCP server

`mcp_server.py` exposes the agent to MCP clients (GitHub Copilot CLI, VS Code, Claude):
`list_stories`, `get_story_details`, `classify_story_module`, `generate_tests`,
`refresh_step_catalog`, `auto_discover`.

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
skills/example.md         skill file template
```

---

## Roadmap

- [x] Pluggable trackers and LLM providers
- [x] Story write-back (stage 10) and optional verification run
- [ ] Design-document RAG with citations in the PR body
- [ ] A/B evaluation: skill-only vs skill + RAG (pass rate, uncovered steps, review edits)
