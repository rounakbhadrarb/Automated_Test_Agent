#!/usr/bin/env python3
"""
generator.py — Uses Copilot GPT-4o to generate:
  1. Gherkin scenarios for the .feature file
  2. Java @Step methods for the StepDef class
  3. (Optional) utility methods for the *Util.java / *Test.java

Each call is a separate, focused LLM prompt that includes:
  - The story context
  - Module skill (from skills/<module>.md)
  - Existing step catalog (to avoid duplicates)
  - The existing feature file header / Background block
"""
import json
import re
import urllib.request
import os
from pathlib import Path

from core import config

COPILOT_API = "https://api.githubcopilot.com/chat/completions"
SKILLS_DIR = Path(__file__).parent.parent / "skills"


def _token():
    with open(os.path.expanduser("~/.copilot/config.json")) as f:
        lines = [l for l in f if not l.strip().startswith("//")]
        cfg = json.loads("".join(lines))
    return list(cfg.get("copilotTokens", {}).values())[0]


def _chat(prompt: str, system: str = None) -> str:
    """Call Copilot GPT-4o with a single prompt; return assistant reply."""
    messages = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    req_body = json.dumps({
        "model": config.llm()["model"],
        "messages": messages,
        "max_tokens": 3000,
        "temperature": 0.2,
    }).encode()

    req = urllib.request.Request(
        COPILOT_API, req_body,
        headers={
            "Authorization": f"Bearer {_token()}",
            "Content-Type": "application/json",
            "Editor-Version": "vscode/1.85.0",
            "Copilot-Integration-Id": "vscode-chat",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=60) as r:
        result = json.loads(r.read().decode())
    return result["choices"][0]["message"]["content"].strip()


def _load_skill(module: str) -> str:
    skill_file = SKILLS_DIR / f"{module}.md"
    if skill_file.exists():
        return skill_file.read_text()
    return f"(no skill file found for module '{module}' — use generic patterns)"


def _feature_header(feature_file_path: str) -> str:
    """Read Feature name and Background block from existing feature file."""
    p = Path(feature_file_path)
    if not p.exists():
        return ""
    content = p.read_text()
    # Extract Feature + Background
    lines = content.split("\n")
    header_lines = []
    in_background = False
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("Feature:"):
            header_lines.append(line)
        elif stripped.startswith("Background:"):
            in_background = True
            header_lines.append(line)
        elif in_background:
            if stripped.startswith("Scenario") or stripped.startswith("@"):
                break
            header_lines.append(line)
    return "\n".join(header_lines)


def generate_scenarios(story: dict, module: str, resolve_info: dict,
                       existing_steps: list[str]) -> str:
    """
    Generate Gherkin scenarios for the story.
    Returns the raw Gherkin text (scenarios only, no Feature: header).
    """
    skill = _load_skill(module)
    feature_header = _feature_header(resolve_info["feature_file"])
    story_id = resolve_info["story_id"]
    story_name = story.get("Name", "")
    story_desc = re.sub(r"<[^>]+>", " ", story.get("Description", "") or "")
    acceptance_criteria = story.get("acceptance_criteria", [])
    ac_text = "\n".join(f"  AC{i+1}: {ac}" for i, ac in enumerate(acceptance_criteria))

    mode = resolve_info["mode"]
    append_note = ""
    if mode == "append":
        append_note = f"""
IMPORTANT: This is APPEND mode. You are adding scenarios to an existing feature file.
- Do NOT include the Feature: line or Background: block — those already exist.
- All new scenarios must be tagged @{story_id}
- Do NOT recreate scenarios that already exist in the file.
"""
    else:
        append_note = f"""
IMPORTANT: This is CREATE mode. Generate the full feature file including Feature: header.
- Tag all scenarios @{story_id}
"""

    existing_steps_text = ""
    if existing_steps:
        sample = existing_steps[:40]
        existing_steps_text = "EXISTING STEPS (reuse these step texts verbatim where applicable):\n"
        existing_steps_text += "\n".join(f'  "{s}"' for s in sample)

    prompt = f"""You are {config.llm()["persona"]} writing Cucumber BDD tests.

## Story
ID: {story_id}
Name: {story_name}
Description: {story_desc[:600]}

## Acceptance Criteria
{ac_text if ac_text else "(see story description)"}

## Module
{module}

## Module Skill File
{skill[:2000]}

## Existing Feature File Header
{feature_header if feature_header else "(new file)"}

{existing_steps_text}

## Task
Generate Cucumber Gherkin scenarios for this story.
{append_note}

Rules:
1. One Scenario per acceptance criterion + 1-2 edge case scenarios
2. Use Given/When/Then/And keywords properly
3. Be specific — use real entity names, class names and API paths from the skill file examples
4. Reuse existing step wording from EXISTING STEPS where the behavior matches
5. New step names should follow the same naming style as existing steps
6. For parametrized values, use double-quoted strings: "value"
7. Output ONLY the Gherkin scenario blocks — no explanations, no markdown fences

Output format example:
  @{story_id}
  Scenario: Verify <description>
    Given <precondition>
    When <action>
    Then <assertion>
"""
    return _chat(prompt)


def generate_stepdef_methods(story: dict, module: str, resolve_info: dict,
                              scenarios_text: str, existing_steps: list[str]) -> str:
    """
    Generate Java @Step methods for new steps in the generated scenarios.
    Returns only the new method bodies (not the full class).
    """
    skill = _load_skill(module)
    story_id = resolve_info["story_id"]
    story_name = story.get("Name", "")
    stepdef_class = resolve_info["stepdef_class"]
    java_package = resolve_info["java_package"]
    util_file = resolve_info.get("util_file", "")
    util_class = Path(util_file).stem if util_file else "helper"

    existing_steps_text = ""
    if existing_steps:
        existing_steps_text = "ALREADY DEFINED steps (DO NOT re-generate these):\n"
        existing_steps_text += "\n".join(f'  "{s}"' for s in existing_steps[:50])

    prompt = f"""You are {config.llm()["persona"]} writing Java Cucumber step definitions.

## Story
ID: {story_id}
Name: {story_name}

## Module: {module}
## StepDef Class: {stepdef_class}
## Package: {java_package}
## Utility Class: {util_class}

## Module Skill File (patterns to follow)
{skill[:2000]}

## New Gherkin Scenarios (the steps that need Java implementations)
{scenarios_text}

{existing_steps_text}

## Task
Generate Java @Step methods for ONLY the NEW steps in the scenarios above.
- Skip any step that already exists in the ALREADY DEFINED list
- Use @Given, @When, @Then, @And from cucumber.api.java.en.*
- Match the annotation regex exactly to the Gherkin step text
  (replace quoted values with (.+?) or (\\d+) as appropriate)
- Implement using the existing utility class {util_class} and helpers described in the skill file
- Use Assert.assertEquals / Assert.assertNotNull for assertions
- Follow the exact code style from the skill file examples
- Add // TODO comment for any logic that needs real implementation details
- Do NOT output the class declaration or imports — output ONLY method bodies

Output ONLY the Java method implementations, no class wrapper, no markdown fences.
Example output format:
    @Given("an order \\"(.+?)\\" with (\\d+) items$")
    public void an_order_with_items(String orderId, int items) {{
        order = helper.createOrder(orderId, items);
        Assert.assertNotNull(order);
    }}
"""
    return _chat(prompt)


def generate_imports_needed(module: str, new_methods_java: str, existing_imports: list[str]) -> list[str]:
    """
    Given the generated Java methods, determine which new imports are needed.
    Returns list of import statements not already in the file.
    """
    skill = _load_skill(module)

    prompt = f"""Given these new Java method bodies for a Cucumber StepDef class:

```java
{new_methods_java[:2000]}
```

Current imports already present (do NOT re-add these):
{chr(10).join(existing_imports[:30])}

Module skill context:
{skill[:500]}

List ONLY the new import statements needed (not already present).
Output one import statement per line, nothing else.
Example:
import com.example.tests.orders.util.OrdersApiHelper;
import org.junit.Assert;
"""
    response = _chat(prompt)
    # Extract only lines that look like import statements
    imports = []
    for line in response.split("\n"):
        line = line.strip()
        if line.startswith("import ") and line.endswith(";"):
            imports.append(line)
    return imports


if __name__ == "__main__":
    # Quick smoke test against the first configured module
    from core.feature_resolver import resolve
    from core.step_catalog import StepCatalog

    module = config.default_module()
    story = {
        "BusinessID": "US-TEST01",
        "Name": "Cancel an order before it is shipped",
        "Description": "<p>A customer can cancel an order until it is shipped</p>",
        "acceptance_criteria": [
            "An unshipped order can be cancelled and its status becomes Cancelled",
            "Cancelling a shipped order returns a validation error",
        ]
    }
    resolve_info = resolve(module, story["Name"], story["BusinessID"])
    existing = StepCatalog().get_module_steps(module)

    print("=" * 60)
    print("GENERATING SCENARIOS...")
    print("=" * 60)
    scenarios = generate_scenarios(story, module, resolve_info, existing)
    print(scenarios)
    print()
    print("=" * 60)
    print("GENERATING STEP METHODS...")
    print("=" * 60)
    print(generate_stepdef_methods(story, module, resolve_info, scenarios, existing))
