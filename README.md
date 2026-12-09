# Automated Test Agent

An LLM-based agent that turns an Agile user story into review-ready Cucumber BDD tests (a
`.feature` file plus Java step definitions) and raises a GitHub pull request, all in one
command.

It is built to fit into an **existing** test suite: before generating anything it indexes
the steps the suite already has, reuses them where the behaviour matches, and writes new
Java only for the steps that are genuinely new.

> Developed as part of an M.Tech (AI & ML) dissertation.

---

## Pipeline

```
Story ID (e.g. US-12345)
      │
      ▼
[1] Story intake         ← Agile tracker over MCP (configurable)
[2] Module classification← keyword rules → LLM fallback
[3] Target resolution    ← APPEND to an existing feature/StepDef or CREATE new ones
[4] Step catalogue       ← index of existing @Given/@When/@Then steps
[5] Design-context RAG   ← (planned) retrieve design-doc passages with citations
[6] Scenario generation  ← LLM + module skill file + existing steps
[7] Step generation      ← Java methods only for unmatched steps
[8] Validation           ← step coverage, duplicates, brace balance, story tags
[9] Write + pull request ← files written locally, then branch → commit → PR
[10] Story write-back    ← (planned) PR link and sources posted to the story
```

Stages 1–4 and 6–9 are implemented. Stages 5 and 10 are on the roadmap below.

---

## Requirements

| Requirement | Details |
|-------------|---------|
| Python | 3.10+ |
| LLM access | GitHub Copilot sign-in (the agent reads the Copilot OAuth token from `~/.copilot/config.json`) |
| Story tracker | An Agile tool that exposes stories through an MCP server |
| GitHub | Token with `repo` scope for the repository that holds the tests |

The CLI uses only the Python standard library. The MCP server additionally needs
`pip install -r requirements.txt`.

---

## Setup

```bash
git clone https://github.com/rounakbhadrarb/Automated_Test_Agent.git
cd Automated_Test_Agent

cp agent_config.example.json agent_config.json   # then edit it
export GITHUB_TOKEN=<token with repo scope>       # optional — falls back to the Copilot token
```

### `agent_config.json`

| Section | What it controls |
|---------|------------------|
| `paths` | Local repository root, test-module folder, feature/Java folders, base Java package |
| `github.repo` | `owner/repo` where pull requests are raised (or set `GITHUB_REPO`) |
| `llm` | Model name and the persona used in prompts |
| `trackers` | MCP endpoint, story-ID pattern, tool names and field mapping for each Agile tracker |
| `modules` | Each test module: keywords, description, default feature/StepDef files, helper class, variants |
| `stepdef_template` | Licence header, default imports, class annotations and base class for new StepDef files |

The config file is looked up at `$AGENT_CONFIG`, then `./agent_config.json`, then
`~/.config/automated-test-agent/agent_config.json`. It is git-ignored.

### Skill files

For every module, add `skills/<module>.md` describing its paths, imports, helper classes,
common steps and worked examples. Start from [`skills/example.md`](skills/example.md).
Real skill files are git-ignored because they describe your own codebase.

### Step catalogue

```bash
python3 -m core.step_catalog --refresh    # scans *StepDef*.java → step_catalog.json
```

---

## Usage

### CLI

```bash
python3 agent.py --story US-12345 --dry-run     # preview, nothing written
python3 agent.py --story US-12345 --no-pr       # write files locally only
python3 agent.py --story US-12345               # write files and raise a PR
python3 agent.py --story US-12345 --module orders
python3 agent.py --list                         # list testing stories
python3 agent.py --auto --limit 3               # process stories without test coverage
```

### MCP server (IDE chat)

Copy `.mcp.example.json` to `.mcp.json`, fix the path, and restart your MCP client.
Tools exposed: `list_stories`, `generate_tests`, `get_story_details`,
`classify_story_module`, `refresh_step_catalog`, `auto_discover`.

---

## Project structure

```
agent.py                 CLI orchestrator
mcp_server.py            MCP server wrapping the same pipeline
core/
  config.py              loads agent_config.json
  story_fetcher.py       MCP client for the Agile tracker
  module_classifier.py   keyword → LLM module classification
  feature_resolver.py    APPEND vs CREATE target resolution
  step_catalog.py        index of existing step definitions
  generator.py           LLM prompts for scenarios, step methods and imports
  validator.py           coverage / duplicate / syntax checks
  writer.py              writes .feature and StepDef files (with .bak backups)
  pr_creator.py          GitHub REST API: branch, commit, pull request
skills/example.md        template for per-module skill files
agent_config.example.json
```

---

## Roadmap

- **Design-context RAG (Stage 5)** — heading-aware chunking of design documents and
  architecture notes, a hybrid BM25 + dense-embedding index filtered by module, rank
  fusion, and top-k passages with source citations added to the generation prompt next
  to the skill file.
- **Story write-back (Stage 10)** — post the PR link, generated scenarios and cited
  sources back to the originating story.
- **Evaluation** — a labelled set of historical stories and an A/B comparison of
  skill-only vs. skill + RAG context (step-reuse ratio, first-pass validation rate,
  acceptance-criteria coverage, reviewer edits).
- Compile gate and a self-correction loop that feeds test failures back to the LLM.
