#!/usr/bin/env python3
"""
module_classifier.py — Classify a story into one of the configured test modules.
Uses keyword matching first; falls back to the LLM if no keyword matches.

Modules, their keywords and descriptions come from agent_config.json.
"""
import re

from core import config
from core.llm import chat


def _keyword_classify(text: str, title: str = "") -> list[str]:
    """Return matching modules, best first. Score = keyword hits, with hits in the
    story title counting three times; ties keep config order."""
    text_lower, title_lower = text.lower(), title.lower()
    scores = {}
    for module, info in config.modules().items():
        if module in config.shared_modules():
            continue
        score = sum(text_lower.count(kw.lower()) + 2 * title_lower.count(kw.lower())
                    for kw in info.get("keywords", []))
        if score:
            scores[module] = score
    return sorted(scores, key=lambda m: -scores[m])


def _llm_classify(story_name: str, story_desc: str) -> list[str]:
    """Ask the LLM to classify when keywords don't give a clear answer."""
    modules = {k: v for k, v in config.modules().items() if k not in config.shared_modules()}
    if not modules:
        return []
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
        answer = chat(prompt, max_tokens=50).lower()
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

    modules = _keyword_classify(combined, name)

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
