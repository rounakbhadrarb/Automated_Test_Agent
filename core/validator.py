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


def _extract_step_regexes(java_methods: str) -> list[str]:
    """Pull all @Given/@When/@Then/@And regexes from Java method text."""
    return re.findall(r'@(?:Given|When|Then|And)\s*\(\s*"([^"]+)"\s*\)', java_methods)


def _regex_matches_step(regex: str, step: str) -> bool:
    """Check if a step annotation regex matches a Gherkin step text."""
    # Convert common step regex patterns to Python regex
    py_regex = regex
    # Replace (.+?) or (.+) with wildcard
    py_regex = py_regex.replace("(.+?)", ".+?").replace("(.+)", ".+")
    py_regex = py_regex.replace("(.*?)", ".*?").replace("(.*)", ".*")
    py_regex = py_regex.replace("(\\d+)", r"\d+")
    # Escape special chars except those already converted
    # Just try a simple full match
    try:
        return bool(re.fullmatch(py_regex, step, re.IGNORECASE))
    except re.error:
        # If regex is invalid Python, do substring check
        return regex.lower() in step.lower() or step.lower() in regex.lower()


def validate(scenarios_text: str, methods_text: str,
             existing_steps: list[str], story_id: str) -> dict:
    """
    Validate the generated content.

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
    new_regexes = _extract_step_regexes(methods_text)
    all_regexes = new_regexes + [r for r in existing_steps]

    # 4. Check step coverage (every Gherkin step should have a Java method)
    uncovered = []
    for step in step_texts:
        covered = any(_regex_matches_step(r, step) for r in all_regexes)
        if not covered:
            uncovered.append(step)

    if uncovered:
        warnings.append(f"Steps without matching Java methods ({len(uncovered)}):")
        for s in uncovered[:5]:
            warnings.append(f"  - '{s}'")

    # 5. Check for duplicate steps vs existing
    duplicates = []
    for regex in new_regexes:
        for existing in existing_steps:
            if _regex_matches_step(existing, regex) or _regex_matches_step(regex, existing):
                duplicates.append(regex)
                break

    if duplicates:
        warnings.append(f"Potentially duplicate steps ({len(duplicates)}):")
        for d in duplicates[:5]:
            warnings.append(f"  - '{d}'")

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
    # Quick self-test
    sample_gherkin = """
  @US-12345
  Scenario: Verify binary model anomaly detection
    Given set model "VehicleAnalysis" of "Binary" type from class "Falc-Test"
    And set anomaly detection flag to "true"
    When run make decision flow
    Then verify anomaly flag is set
"""
    sample_java = """
    @Given("set anomaly detection flag to \\"(.+?)\\"$")
    public void set_anomaly_flag(String flag) {
        model.setAnomalyFlag(flag);
    }

    @When("run make decision flow")
    public void run_make_decision() {
        analyticTest.runMakeDecision();
    }

    @Then("verify anomaly flag is set")
    public void verify_anomaly_flag() {
        Assert.assertTrue(model.isAnomalyFlagSet());
    }
"""
    existing = ['set model "(.+?)" of "(.+?)" type from class "(.+?)"$']
    result = validate(sample_gherkin, sample_java, existing, "US-12345")
    print_report(result)
