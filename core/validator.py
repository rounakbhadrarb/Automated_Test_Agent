#!/usr/bin/env python3
"""
validator.py — Validates generated Gherkin and Java before writing to disk.

Checks:
  1. Every Gherkin step in generated scenarios has a matching @Step regex in the generated methods
  2. No generated steps are duplicates of existing steps in the StepDef
  3. Java methods have balanced braces
  4. Generated scenarios are properly tagged with the story ID
"""
import re
from pathlib import Path


def _extract_step_texts(gherkin: str) -> list[str]:
    """Pull all step texts from Gherkin scenarios."""
    steps = []
    for line in gherkin.split("\n"):
        stripped = line.strip()
        for keyword in ("Given ", "When ", "Then ", "And ", "But "):
            if stripped.startswith(keyword):
                steps.append(stripped[len(keyword):].strip())
                break
    return steps


STEP_ANNOTATION = re.compile(r'@(?:Given|When|Then|And|But)\s*\(\s*"((?:[^"\\]|\\.)*)"\s*\)')

CUCUMBER_PARAMS = {
    "int": r"-?\d+", "long": r"-?\d+", "short": r"-?\d+", "byte": r"-?\d+", "biginteger": r"-?\d+",
    "float": r"-?\d*\.?\d+", "double": r"-?\d*\.?\d+", "bigdecimal": r"-?\d*\.?\d+",
    "string": r"(?:\"[^\"]*\"|'[^']*')", "word": r"[^\s]+", "": r".*",
}


def unescape_java(literal: str) -> str:
    """Turn the content of a Java string literal into the real annotation text."""
    return re.sub(r"\\(.)", r"\1", literal)


def extract_step_patterns(java_source: str) -> list[str]:
    """All @Given/@When/@Then/@And/@But annotation texts in a piece of Java code."""
    return [unescape_java(m) for m in STEP_ANNOTATION.findall(java_source)]


# kept for backwards compatibility
_extract_step_regexes = extract_step_patterns


def is_regex(pattern: str) -> bool:
    """Cucumber's own rule: ^...$ or /.../ means regular expression, otherwise Cucumber expression."""
    from core import config
    if config.step_style() == "regex":
        return True
    return pattern.startswith("^") or pattern.endswith("$") or (pattern.startswith("/") and pattern.endswith("/"))


def cucumber_expression_to_regex(expr: str) -> str:
    """Translate a Cucumber expression ({int}, {string}, optional (s), alternation a/b) to a Python regex."""
    out = []
    i = 0
    token = re.compile(r"\{(\w*)\}|\(([^)]*)\)|([^\s{}()/]+(?:/[^\s{}()/]+)+)")
    for m in token.finditer(expr):
        out.append(re.escape(expr[i:m.start()]))
        if m.group(1) is not None:
            out.append(CUCUMBER_PARAMS.get(m.group(1).lower(), r".+?"))
        elif m.group(2) is not None:
            out.append(f"(?:{re.escape(m.group(2))})?")
        else:
            out.append("(?:" + "|".join(re.escape(alt) for alt in m.group(3).split("/")) + ")")
        i = m.end()
    out.append(re.escape(expr[i:]))
    return "".join(out)


def step_pattern_to_regex(pattern: str) -> str:
    if is_regex(pattern):
        return pattern.strip("/").lstrip("^").rstrip("$")
    return cucumber_expression_to_regex(pattern)


def _regex_matches_step(pattern: str, step: str) -> bool:
    """Does a step-definition pattern (Cucumber expression or regex) match a Gherkin step text?"""
    try:
        return bool(re.fullmatch(step_pattern_to_regex(pattern), step))
    except re.error:
        return pattern.lower() == step.lower()


_PARAM_TYPES = {
    # {double}/{float} also match whole numbers, so all numeric types overlap at runtime
    "string": "string", "int": "number", "long": "number", "short": "number", "byte": "number",
    "biginteger": "number", "float": "number", "double": "number", "bigdecimal": "number",
}


def _param_type(token: str) -> str:
    """Rough type of a Cucumber parameter or regex group; "any" matches every type."""
    t = token.strip("{}()").lower()
    if t in _PARAM_TYPES:
        return _PARAM_TYPES[t]
    if "\\d" in t or "0-9" in t:
        return "number"
    return "any"


def _normalise_pattern(pattern: str) -> tuple[str, list[str]]:
    """Pattern skeleton used for duplicate detection: parameters and groups become {},
    with their types kept separately so {string} and number variants stay distinct."""
    p = pattern.strip().lstrip("^").rstrip("$").lower()
    p = re.sub(r'\\?"\(\.\+\??\)\\?"|"\{string\}"', "{string}", p)
    types = [_param_type(m) for m in re.findall(r"\{[^}]*\}|\([^)]*\)", p)]
    p = re.sub(r"\{[^}]*\}|\([^)]*\)", "{}", p)
    return re.sub(r"\s+", " ", p), types


def _same_step(a: str, b: str) -> bool:
    (skel_a, types_a), (skel_b, types_b) = _normalise_pattern(a), _normalise_pattern(b)
    return skel_a == skel_b and all(x == y or "any" in (x, y) for x, y in zip(types_a, types_b))


def split_methods(methods_text: str) -> list[tuple[str, str]]:
    """Split generated Java into (annotation pattern, method source) chunks."""
    starts = [m for m in STEP_ANNOTATION.finditer(methods_text)]
    chunks = []
    for i, m in enumerate(starts):
        end = starts[i + 1].start() if i + 1 < len(starts) else len(methods_text)
        chunks.append((unescape_java(m.group(1)), methods_text[m.start():end]))
    return chunks


def remove_duplicate_methods(methods_text: str, known_steps: list[str]) -> tuple[str, list[str]]:
    """
    Drop generated methods whose step already exists (anywhere in the glue) or that the
    LLM produced twice. Returns (cleaned methods text, removed patterns).
    """
    chunks = split_methods(methods_text)
    if not chunks:
        return methods_text, []
    prefix = methods_text[:STEP_ANNOTATION.search(methods_text).start()]
    kept, removed, seen = [], [], list(known_steps)
    for pattern, source in chunks:
        if any(_same_step(pattern, k) for k in seen):
            removed.append(pattern)
            continue
        kept.append(source)
        seen.append(pattern)
    return prefix + "".join(kept).rstrip() + "\n", removed


def validate(scenarios_text: str, methods_text: str,
             existing_steps: list[str], story_id: str,
             all_known_steps: list[str] = None) -> dict:
    """
    Validate the generated content.

    existing_steps   steps visible to this module (module + shared modules)
    all_known_steps  every step in the glue path — used for duplicate / ambiguity checks

    Returns:
        {
          "ok": bool,
          "warnings": [str],
          "errors": [str],
          "uncovered_steps": [str],   # steps in Gherkin with no Java method
          "duplicate_steps": [str],   # new steps that already exist
        }
    """
    errors = []
    warnings = []

    # 1. Check story tag is present
    if story_id and f"@{story_id}" not in scenarios_text:
        warnings.append(f"Scenarios are not tagged @{story_id}")

    # 2. Check Gherkin has at least one scenario
    scenario_count = scenarios_text.count("Scenario:")
    if scenario_count == 0:
        errors.append("No Scenario: blocks found in generated Gherkin")

    # 3. Extract steps and regexes
    step_texts = _extract_step_texts(scenarios_text)
    new_regexes = extract_step_patterns(methods_text)
    known = list(dict.fromkeys((all_known_steps or []) + list(existing_steps)))
    all_regexes = new_regexes + known

    # 4. Check step coverage (every Gherkin step should have a Java method)
    uncovered = []
    for step in step_texts:
        covered = any(_regex_matches_step(r, step) for r in all_regexes)
        if not covered:
            uncovered.append(step)

    if uncovered:
        errors.append(f"Steps without matching Java methods ({len(uncovered)}):")
        for s in uncovered[:5]:
            errors.append(f"  - '{s}'")

    # 4b. A step matched by more than one definition makes Cucumber fail (ambiguous step)
    ambiguous = [step for step in step_texts if sum(_regex_matches_step(r, step) for r in all_regexes) > 1]
    if ambiguous:
        warnings.append(f"Ambiguous steps — matched by more than one definition ({len(ambiguous)}):")
        for a in ambiguous[:5]:
            warnings.append(f"  - '{a}'")

    # 5. Check for duplicate steps vs existing
    duplicates = []
    for regex in new_regexes:
        for existing in known:
            if _same_step(existing, regex):
                duplicates.append(regex)
                break

    if duplicates:
        errors.append(f"Generated steps that already exist — would cause DuplicateStepDefinitionException ({len(duplicates)}):")
        for d in duplicates[:5]:
            errors.append(f"  - '{d}'")

    # 6. Check Java brace balance
    if methods_text:
        open_braces = methods_text.count("{")
        close_braces = methods_text.count("}")
        if open_braces != close_braces:
            errors.append(
                f"Java brace mismatch in generated methods: {open_braces} open, {close_braces} close"
            )

    # 7. Warn if no Java methods generated
    if not new_regexes and methods_text:
        warnings.append("No @Given/@When/@Then annotations found in generated methods")
    elif not methods_text.strip():
        warnings.append("Empty Java methods text — methods may not have been generated")

    ok = len(errors) == 0
    return {
        "ok": ok,
        "errors": errors,
        "warnings": warnings,
        "uncovered_steps": uncovered,
        "duplicate_steps": duplicates,
        "stats": {
            "scenarios": scenario_count,
            "gherkin_steps": len(step_texts),
            "new_methods": len(new_regexes),
            "covered": len(step_texts) - len(uncovered),
        }
    }


def step_reuse(scenarios_text: str, known_steps: list[str]) -> dict:
    """How many Gherkin steps are served by step definitions that already existed."""
    steps = _extract_step_texts(scenarios_text)
    reused = sum(1 for st in steps if any(_regex_matches_step(r, st) for r in known_steps))
    return {"steps": len(steps), "reused": reused,
            "ratio": round(reused / len(steps), 3) if steps else None}


def print_report(result: dict):
    print(f"\n{'='*50}")
    print(f"Validation: {'✅ PASS' if result['ok'] else '❌ FAIL'}")
    stats = result.get("stats", {})
    print(f"  Scenarios  : {stats.get('scenarios', 0)}")
    print(f"  Steps      : {stats.get('gherkin_steps', 0)}")
    print(f"  New methods: {stats.get('new_methods', 0)}")
    print(f"  Coverage   : {stats.get('covered', 0)}/{stats.get('gherkin_steps', 0)}")

    if result["errors"]:
        print("\n❌ ERRORS:")
        for e in result["errors"]:
            print(f"  {e}")
    if result["warnings"]:
        print("\n⚠ WARNINGS:")
        for w in result["warnings"]:
            print(f"  {w}")
    print("=" * 50)


if __name__ == "__main__":
    sample_gherkin = """
  @US-12345
  Scenario: Cancel an order
    Given an order "ORD-1" with 2 items
    When the order is cancelled
    Then the response status code should be 200
    And the order status should be "Cancelled"
"""
    sample_java = """
    @When("the order is cancelled")
    public void the_order_is_cancelled() { }

    @Then("the order status should be {string}")
    public void the_order_status_should_be(String status) { }
"""
    existing = ['an order {string} with {int} item(s)', 'the response status code should be {int}']
    result = validate(sample_gherkin, sample_java, existing, "US-12345")
    print_report(result)
