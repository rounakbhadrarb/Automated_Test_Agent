#!/usr/bin/env python3
"""
module_classifier.py — Classify a story into one of the configured test modules.
Uses keyword matching first; falls back to the LLM if no keyword matches.

Modules, their keywords and descriptions come from agent_config.json.
"""
import re
import json
import urllib.request
import os

from core import config

COPILOT_API = "https://api.githubcopilot.com/chat/completions"
COPILOT_CFG = os.path.expanduser("~/.copilot/config.json")


def _get_copilot_token():
    with open(COPILOT_CFG) as f:
        lines = [l for l in f if not l.strip().startswith("//")]
        cfg = json.loads("".join(lines))
    return list(cfg.get("copilotTokens", {}).values())[0]


def _keyword_classify(text: str) -> list[str]:
    """Return list of matching modules (may be multiple). Config order = priority."""
    text_lower = text.lower()
    matches = []
    for module, info in config.modules().items():
        if any(kw.lower() in text_lower for kw in info.get("keywords", [])):
            if module not in matches:
                matches.append(module)
    return matches


def _llm_classify(story_name: str, story_desc: str) -> list[str]:
    """Ask the LLM to classify when keywords don't give a clear answer."""
    modules = config.modules()
    if not modules:
        return []
    token = _get_copilot_token()
    modules_desc = "\n".join(
        f"- {name}: {info.get('description', '')}" for name, info in modules.items()
    )
    names = ", ".join(modules)
    prompt = f"""Given this testing story, which test module(s) does it belong to?

Story name: {story_name}
Story description: {story_desc[:500]}

Modules:
{modules_desc}

Respond with ONLY a comma-separated list of module names from:
{names}
"""
    try:
        resp = urllib.request.urlopen(
            urllib.request.Request(
                COPILOT_API,
                json.dumps({
                    "model": config.llm()["model"],
                    "messages": [{"role": "user", "content": prompt}],
                    "max_tokens": 50,
                }).encode(),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                    "Editor-Version": "vscode/1.85.0",
                    "Copilot-Integration-Id": "vscode-chat",
                },
                method="POST",
            ),
            timeout=20,
        )
        result = json.loads(resp.read().decode())
        answer = result["choices"][0]["message"]["content"].strip().lower()
        return [m.strip() for m in answer.split(",") if m.strip() in modules]
    except Exception as e:
        print(f"  ⚠ LLM classify failed: {e} — using default module")
        return []


def classify_module(story: dict, verbose=True) -> list[str]:
    """
    Classify a story dict into one or more modules.
    Returns list of module names (usually just one).
    """
    name = story.get("Name", "")
    desc = story.get("Description", "") or ""
    desc = re.sub(r"<[^>]+>", " ", desc)
    combined = f"{name} {desc}"

    modules = _keyword_classify(combined)

    if verbose:
        if modules:
            print(f"  Module (keyword match): {', '.join(modules)}")
        else:
            print(f"  No keyword match — asking the LLM...")

    if not modules:
        modules = _llm_classify(name, desc)
        if verbose and modules:
            print(f"  Module (LLM): {', '.join(modules)}")

    if not modules and config.default_module():
        modules = [config.default_module()]

    return modules


if __name__ == "__main__":
    import sys
    text = " ".join(sys.argv[1:]) or "Verify order cancellation"
    story = {"Name": text, "Description": ""}
    print(f"Text: {text}")
    print(f"Result: {classify_module(story)}")
