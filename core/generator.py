#!/usr/bin/env python3
"""
generator.py — Uses the configured LLM (see core/llm.py) to generate:
  1. Gherkin scenarios for the .feature file
  2. Java step methods for the StepDef class
  3. The import statements those methods need

Each call is a separate, focused prompt that includes:
  - The story context and acceptance criteria
  - Module skill files (<skills_dir>/<module>.md plus shared modules, e.g. common.md)
  - Existing step catalog (to reuse steps and avoid duplicates)
  - The existing feature file header / Background block
"""
import re
from pathlib import Path

from core import config
from core.llm import chat as _chat


def _load_skill(module: str) -> str:
    """Module skill plus the skills of shared modules (e.g. common conventions)."""
    parts = []
    for name in [*config.shared_modules(), module]:
        skill_file = config.skills_dir() / f"{name}.md"
        if skill_file.exists() and name not in [p[0] for p in parts]:
            parts.append((name, skill_file.read_text()))
    if not parts:
        return f"(no skill file found for module '{module}' — use generic patterns)"
    return "\n\n".join(text for _, text in parts)


def _style_rules() -> dict:
    """Prompt fragments that depend on the configured step_style."""
    if config.step_style() == "regex":
        return {
            "gherkin": 'For parametrised values, use double-quoted strings: "value"',
            "java": ("Write the annotation as a regular expression that matches the step text exactly "
                     "(replace quoted values with \\\"(.+?)\\\" and numbers with (\\d+), end with $)"),
            "example": '''    @Given("^an order \\"(.+?)\\" with (\\d+) items$")
    public void an_order_with_items(String orderId, int items) {
        // ...
    }''',
        }
    return {
        "gherkin": 'Put text parameters in double quotes ("value") and leave numbers unquoted',
        "java": ("Write the annotation as a Cucumber expression: {string} for quoted text, {int} for whole "
                 "numbers, {double} for decimals, {word} for a single unquoted word. Do NOT use regex"),
        "example": '''    @When("I request the order with id {string} and {int} items")
    public void i_request_the_order_with_id_and_items(String id, int items) {
        // ...
    }''',
    }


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
                       existing_steps: list[str], design_context: str = "") -> str:
    """
    Generate Gherkin scenarios for the story.
    design_context: the "## DESIGN CONTEXT" block from stage 5 (RAG), or "" for a skill-only run.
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
        sample = existing_steps[:80]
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
{skill[:6000]}

## Existing Feature File Header
{feature_header if feature_header else "(new file)"}

{existing_steps_text}

{design_context}

## Task
Generate Cucumber Gherkin scenarios for this story.
{append_note}

Rules:
1. One Scenario per acceptance criterion + 1-2 edge case scenarios
2. Use Given/When/Then/And keywords properly
3. Be specific — use real entity names, class names and API paths from the skill file examples
4. Reuse a step from EXISTING STEPS only when it performs exactly the needed action (same endpoint / operation); if the action differs, write a new step that names it clearly (e.g. "I request the carts of user 33")
5. New step names should follow the same naming style as existing steps
6. {_style_rules()["gherkin"]}
7. Use only facts stated in the story, acceptance criteria, skill file{" or DESIGN CONTEXT" if design_context else ""} — never invent status codes or messages
8. Output ONLY the Gherkin scenario blocks — no explanations, no markdown fences

Output format example:
{"  # Sources: D1, D2" + chr(10) if design_context else ""}  @{story_id}
  Scenario: Verify <description>
    Given <precondition>
    When <action>
    Then <assertion>
"""
    return _chat(prompt)


def generate_stepdef_methods(story: dict, module: str, resolve_info: dict,
                              scenarios_text: str, existing_steps: list[str],
                              design_context: str = "") -> str:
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
        existing_steps_text += "\n".join(f'  "{s}"' for s in existing_steps[:80])

    prompt = f"""You are {config.llm()["persona"]} writing Java Cucumber step definitions.

## Story
ID: {story_id}
Name: {story_name}

## Module: {module}
## StepDef Class: {stepdef_class}
## Package: {java_package}
## Utility Class: {util_class}

## Module Skill File (patterns to follow)
{skill[:6000]}

## New Gherkin Scenarios (the steps that need Java implementations)
{scenarios_text}

{existing_steps_text}

{design_context}

## Task
Generate Java step methods for ONLY the NEW steps in the scenarios above.
- Skip any step that already exists in the ALREADY DEFINED list (shared steps included)
- Use @Given, @When, @Then from io.cucumber.java.en.*
- {_style_rules()["java"]}
- The annotation text must match the Gherkin step text exactly (after parameters are substituted)
- Implement the logic using the helpers, fields and assertion library described in the skill file
- Follow the exact code style from the skill file examples
- Map.of / List.of reject null values — use a HashMap when a value may be null or missing
- Add a // TODO comment only for logic that genuinely needs information you do not have
- Do NOT output the class declaration, constructor, fields or imports — output ONLY the methods

Output ONLY the Java method implementations, no class wrapper, no markdown fences.
Example output format:
{_style_rules()["example"]}
"""
    return _chat(prompt)


def _project_classes() -> dict[str, set[str]]:
    """Simple class name -> fully qualified names, read from the test source tree."""
    classes: dict[str, set[str]] = {}
    root = config.java_root()
    if not root.is_dir():
        return classes
    for path in root.rglob("*.java"):
        try:
            head = path.read_text(errors="ignore")[:4000]
        except OSError:
            continue
        m = re.search(r"^\s*package\s+([\w.]+)\s*;", head, re.M)
        fqcn = f"{m.group(1)}.{path.stem}" if m else path.stem
        classes.setdefault(path.stem, set()).add(fqcn)
    return classes


def _package_root(fqcns: set[str]) -> str:
    """Longest package prefix shared by every project class (e.g. com.demo.framework), at least two parts."""
    pkgs = [fq.rsplit(".", 1)[0].split(".") for fq in fqcns if "." in fq]
    if not pkgs:
        return ""
    root = []
    for parts in zip(*pkgs):
        if len(set(parts)) != 1:
            break
        root.append(parts[0])
    return ".".join(root) if len(root) >= 2 else ""


def resolve_project_imports(imports: list[str], methods_java: str, existing_imports: list[str],
                            package: str = "", classes: dict[str, set[str]] | None = None) -> list[str]:
    """
    Check imports that point into the project's own packages against the real source tree.
    The LLM only sees the skill file, so it can guess a wrong package for a project class
    (e.g. com.demo.framework.api.ApiClient instead of ...client.ApiClient), which breaks
    compilation. Wrong guesses are rewritten when the class name is unique, otherwise dropped;
    project classes used in the methods but not imported are added.
    """
    classes = _project_classes() if classes is None else classes
    if not classes:
        return imports
    known = {fq for fqs in classes.values() for fq in fqs}
    base = _package_root(known) or config.base_package()
    imported = {re.sub(r"^import\s+(static\s+)?|\s*;$", "", i).rsplit(".", 1)[-1] for i in existing_imports}

    def unique(simple: str) -> str | None:
        fqs = classes.get(simple, set())
        return next(iter(fqs)) if len(fqs) == 1 else None

    resolved: list[str] = []
    for stmt in imports:
        m = re.match(r"^import\s+(static\s+)?([\w.]+?)(\.\*)?\s*;$", stmt)
        if not m or not m.group(2).startswith(base + "."):
            resolved.append(stmt)
            continue
        static, target, star = m.group(1) or "", m.group(2), m.group(3) or ""
        cls_path, member = (target.rsplit(".", 1) if static and not star else (target, ""))
        if cls_path in known or (star and not static and any(fq.startswith(cls_path + ".") for fq in known)):
            resolved.append(stmt)
            continue
        fixed = unique(cls_path.rsplit(".", 1)[-1])
        if not fixed:
            print(f"  ⚠️  Dropped import of unknown project class: {stmt}")
            continue
        if not static and fixed.rsplit(".", 1)[0] == package:
            continue  # same package, no import needed
        new = f"import {static}{fixed}{'.' + member if member else ''}{star};"
        print(f"  🔧 Import corrected from source tree: {stmt} → {new}")
        resolved.append(new)

    code = re.sub(r'"(?:\\.|[^"\\])*"', '""', methods_java)  # ignore words inside string literals
    used = set(re.findall(r"\b([A-Z]\w*)\b", code))
    have = imported | {re.sub(r"^import\s+(static\s+)?|\s*;$", "", i).rsplit(".", 1)[-1] for i in resolved}
    for simple in sorted(used & classes.keys() - have):
        fq = unique(simple)
        if fq and fq.startswith(base + ".") and fq.rsplit(".", 1)[0] != package:
            resolved.append(f"import {fq};")

    out = []
    for stmt in resolved:
        if stmt not in out and stmt not in existing_imports:
            out.append(stmt)
    return out


def generate_imports_needed(module: str, new_methods_java: str, existing_imports: list[str],
                            package: str = "") -> list[str]:
    """
    Given the generated Java methods, determine which new imports are needed.
    Returns list of import statements not already in the file.
    """
    skill = _load_skill(module)

    prompt = f"""Given these new Java method bodies for a Cucumber StepDef class:

```java
{new_methods_java[:2000]}
```

Current imports already present (do NOT re-add these). Remember java.lang needs no import:
{chr(10).join(existing_imports[:30])}

Module skill context:
{skill[:500]}

List ONLY the new import statements needed (not already present).
Output one import statement per line, nothing else.
Example:
import java.util.Map;
import static org.assertj.core.api.Assertions.assertThat;
"""
    response = _chat(prompt, max_tokens=400)
    # Extract only lines that look like import statements
    imports = []
    for line in response.split("\n"):
        line = line.strip()
        if line.startswith("import ") and line.endswith(";") and line not in existing_imports:
            imports.append(line)
    # Cucumber annotations are known for certain — never leave them to the LLM
    for keyword in sorted(set(re.findall(r"^\s*@(Given|When|Then|And|But)\(", new_methods_java, re.M))):
        stmt = f"import io.cucumber.java.en.{keyword};"
        if stmt not in existing_imports and "import io.cucumber.java.en.*;" not in existing_imports \
                and stmt not in imports:
            imports.append(stmt)
    return resolve_project_imports(imports, new_methods_java, existing_imports, package)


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
