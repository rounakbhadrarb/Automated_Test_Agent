#!/usr/bin/env python3
"""
config.py — Loads agent settings from agent_config.json.

Lookup order for the config file:
  1. AGENT_CONFIG environment variable
  2. <agent root>/agent_config.json
  3. ~/.config/automated-test-agent/agent_config.json
  4. <agent root>/agent_config.example.json (the bundled demo configuration)

Relative paths:
  - paths.repo_root is resolved against the folder that holds the config file.
  - paths.test_module, paths.skills_dir, paths.design_docs_dir and a json tracker's
    "path" are resolved against repo_root.

A few values can be overridden from the environment (GITHUB_REPO, GITHUB_TOKEN, and
AGENT_REPO_ROOT, which points the agent at another checkout such as an evaluation worktree).
"""
import json
import os
from functools import lru_cache
from pathlib import Path

AGENT_ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_FILE = AGENT_ROOT / "agent_config.example.json"


def _candidates():
    env = os.environ.get("AGENT_CONFIG")
    if env:
        yield Path(env).expanduser()
    yield AGENT_ROOT / "agent_config.json"
    yield Path("~/.config/automated-test-agent/agent_config.json").expanduser()
    yield EXAMPLE_FILE


@lru_cache(maxsize=1)
def config_file() -> Path:
    for path in _candidates():
        if path.exists():
            return path.resolve()
    raise FileNotFoundError("No agent_config.json found and the example file is missing")


@lru_cache(maxsize=1)
def load() -> dict:
    return json.loads(config_file().read_text())


def _resolve(value: str, base: Path) -> Path:
    p = Path(os.path.expandvars(value)).expanduser()
    return p if p.is_absolute() else (base / p).resolve()


def _paths() -> dict:
    return load().get("paths", {})


def repo_root() -> Path:
    override = os.environ.get("AGENT_REPO_ROOT", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return _resolve(_paths()["repo_root"], config_file().parent)


def repo_path(value: str) -> Path:
    """Resolve a path from the config relative to the repository root."""
    return _resolve(value, repo_root())


def test_module_root() -> Path:
    return repo_path(_paths().get("test_module", "."))


def features_root() -> Path:
    return test_module_root() / _paths().get("features_dir", "src/test/resources/features")


def java_root() -> Path:
    return test_module_root() / _paths().get("java_dir", "src/test/java")


def base_package() -> str:
    return _paths().get("base_package", "com.example.tests")


def skills_dir() -> Path:
    value = _paths().get("skills_dir")
    return repo_path(value) if value else AGENT_ROOT / "skills"


def design_docs_dir() -> Path | None:
    value = _paths().get("design_docs_dir")
    return repo_path(value) if value else None


RAG_DEFAULTS = {
    "enabled": True,
    "sources": ["docs/design/**/*.md", "**/AGENTS.md"],
    "exclude": ["build/**", ".gradle/**", "node_modules/**", ".git/**"],
    "module_map": {},
    "chunk": {"target_tokens": 350, "max_tokens": 600, "overlap_tokens": 50, "min_tokens": 25},
    "retrieval": {"candidates": 20, "rrf_k": 60, "top_k": 6, "token_budget": 1800,
                  "max_per_section": 2, "dense_weight": 1.0, "bm25_weight": 1.0},
    "embeddings": {"provider": "copilot", "model": "text-embedding-3-small", "batch_size": 64},
    "index_file": "cache/rag_index.json",
}


def rag() -> dict:
    """RAG settings with defaults; nested sections are merged key by key."""
    user = load().get("rag", {})
    merged = {**RAG_DEFAULTS, **user}
    for section in ("chunk", "retrieval", "embeddings"):
        merged[section] = {**RAG_DEFAULTS[section], **user.get(section, {})}
    if "sources" not in user and design_docs_dir():
        rel = os.path.relpath(design_docs_dir(), repo_root())
        merged["sources"] = [f"{rel}/**/*.md", "**/AGENTS.md"]
    return merged


def modules() -> dict:
    return load().get("modules", {})


def default_module() -> str:
    cfg = load()
    return cfg.get("default_module") or next(iter(modules()), "")


def shared_modules() -> list:
    """Modules whose steps are reusable from every other module (e.g. common assertions)."""
    return load().get("shared_modules", [])


def step_style() -> str:
    """'cucumber-expressions' ({int}, {string}) or 'regex' ((\\d+), \"(.+?)\")."""
    return load().get("step_style", "cucumber-expressions")


def trackers() -> list:
    return [t for t in load().get("trackers", []) if t.get("enabled", True)]


def github_repo() -> str:
    return os.environ.get("GITHUB_REPO", "").strip() or load().get("github", {}).get("repo", "")


def github_token() -> str:
    """GitHub token: $GITHUB_TOKEN, then the env var named in github.token_env."""
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        return token
    env_name = load().get("github", {}).get("token_env")
    return os.environ.get(env_name, "").strip() if env_name else ""


def llm() -> dict:
    return {
        "provider": "copilot",
        "model": "gpt-4o",
        "persona": "a senior QA automation engineer",
        "temperature": 0.2,
        "max_tokens": 3000,
        **load().get("llm", {}),
    }


def stepdef_template() -> dict:
    return load().get("stepdef_template", {})
