#!/usr/bin/env python3
"""
config.py — Loads agent settings from agent_config.json.

Lookup order for the config file:
  1. AGENT_CONFIG environment variable
  2. <agent root>/agent_config.json
  3. ~/.config/automated-test-agent/agent_config.json

Copy agent_config.example.json to one of these locations and edit it.
A few values can be overridden from the environment (GITHUB_REPO, GITHUB_TOKEN).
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


@lru_cache(maxsize=1)
def load() -> dict:
    for path in _candidates():
        if path.exists():
            return json.loads(path.read_text())
    # Fall back to the example so imports and --help still work
    return json.loads(EXAMPLE_FILE.read_text())


def repo_root() -> Path:
    return Path(load()["paths"]["repo_root"]).expanduser()


def test_module_root() -> Path:
    return repo_root() / load()["paths"]["test_module"]


def features_root() -> Path:
    return test_module_root() / load()["paths"].get("features_dir", "src/test/resources/features")


def java_root() -> Path:
    return test_module_root() / load()["paths"].get("java_dir", "src/test/java")


def base_package() -> str:
    return load()["paths"].get("base_package", "com.example.tests")


def modules() -> dict:
    return load().get("modules", {})


def default_module() -> str:
    cfg = load()
    return cfg.get("default_module") or next(iter(modules()), "")


def trackers() -> list:
    return load().get("trackers", [])


def github_repo() -> str:
    return os.environ.get("GITHUB_REPO", "").strip() or load().get("github", {}).get("repo", "")


def llm() -> dict:
    return {"model": "gpt-4o", "persona": "a senior QA automation engineer", **load().get("llm", {})}


def stepdef_template() -> dict:
    return load().get("stepdef_template", {})
