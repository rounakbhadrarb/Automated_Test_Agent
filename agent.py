#!/usr/bin/env python3
"""
agent.py — Automated Test Agent entry point.

Usage:
  python3 agent.py --story US-12345
  python3 agent.py --story US-12345 --dry-run
  python3 agent.py --story US-12345 --module orders
  python3 agent.py --auto
  python3 agent.py --list

This is the orchestrator: it calls each core module in sequence to:
  1. Fetch the story from the Agile tracker (MCP)
  2. Classify module
  3. Resolve feature file (APPEND vs CREATE)
  4. Load step catalog
  5. Generate scenarios + step methods
  6. Validate
  7. Write to local codebase
  8. Raise PR (optional, --no-pr to skip)
  9. Update story with PR link (optional, --no-story-update to skip)
"""

import argparse
import json
import os
import sys
from pathlib import Path

# Make sure core/ is importable
sys.path.insert(0, str(Path(__file__).parent))

from core.story_fetcher import client_for, default_client
from core.module_classifier import classify_module
from core.feature_resolver import resolve
from core.step_catalog import StepCatalog
from core.generator import generate_scenarios, generate_stepdef_methods, generate_imports_needed
from core.validator import validate, print_report
from core.writer import append_to_feature, create_feature_file, append_to_stepdef, create_stepdef_file
from core.pr_creator import create_pr


def run_story(story_id: str, force_module: str = None,
              dry_run: bool = False, no_pr: bool = False,
              no_story_update: bool = False, verbose: bool = True) -> dict:
    """
    Full end-to-end flow for a single story.
    Returns a result dict.
    """
    print(f"\n{'='*60}")
    print(f"🔍 Automated Test Agent — Processing: {story_id}")
    print(f"{'='*60}")

    print(f"\n[1/9] Fetching story {story_id}...")
    # Auto-select tracker based on story ID format
    client = client_for(story_id)
    print(f"  Using {client.name}")
    story = client.get_story_details(story_id)
    if not story:
        print(f"  ❌ Story {story_id} not found")
        return {"ok": False, "error": f"Story not found: {story_id}"}

    story_name = story.get("Name", "")
    story_desc = story.get("Description", "")
    acs = story.get("acceptance_criteria", [])
    print(f"  ✅ {story_name}")
    print(f"  ACs: {len(acs)}")

    # ── STEP 2: Classify module ────────────────────────────────────────
    print(f"\n[2/9] Classifying module...")
    if force_module:
        modules = [force_module]
        print(f"  Module (forced): {force_module}")
    else:
        modules = classify_module(story, verbose=verbose)

    if not modules:
        return {"ok": False, "error": "Could not classify module"}

    # For now process the first classified module
    # TODO: handle multi-module stories
    module = modules[0]

    # ── STEP 3: Resolve feature file ──────────────────────────────────
    print(f"\n[3/9] Resolving feature file for module '{module}'...")
    combined_text = f"{story_name} {story_desc}"
    resolve_info = resolve(module, combined_text, story_id)

    mode = resolve_info["mode"]
    feature_file = resolve_info["feature_file"]
    stepdef_file = resolve_info["stepdef_file"]
    print(f"  Mode     : {'APPEND to existing' if mode == 'append' else 'CREATE new file'}")
    print(f"  Feature  : {Path(feature_file).name}")
    print(f"  StepDef  : {Path(stepdef_file).name}")

    # ── STEP 4: Load step catalog ──────────────────────────────────────
    print(f"\n[4/9] Loading step catalog...")
    catalog = StepCatalog()
    existing_steps = catalog.get_module_steps(module)
    print(f"  Existing steps in {module}: {len(existing_steps)}")

    # ── STEP 5: Generate scenarios ──────────────────────────────────────
    print(f"\n[5/9] Generating Gherkin scenarios...")
    try:
        scenarios_text = generate_scenarios(story, module, resolve_info, existing_steps)
        scenario_count = scenarios_text.count("Scenario:")
        print(f"  Generated {scenario_count} scenarios")
        if verbose:
            print("\n" + scenarios_text[:1000] + ("..." if len(scenarios_text) > 1000 else ""))
    except Exception as e:
        return {"ok": False, "error": f"Scenario generation failed: {e}"}

    # ── STEP 6: Generate step methods ──────────────────────────────────
    print(f"\n[6/9] Generating Java step methods...")
    try:
        methods_text = generate_stepdef_methods(
            story, module, resolve_info, scenarios_text, existing_steps
        )
        method_count = methods_text.count("@Given") + methods_text.count("@When") + \
                       methods_text.count("@Then") + methods_text.count("@And")
        print(f"  Generated {method_count} step methods")
        if verbose:
            print("\n" + methods_text[:1000] + ("..." if len(methods_text) > 1000 else ""))
    except Exception as e:
        return {"ok": False, "error": f"Method generation failed: {e}"}

    # ── STEP 7: Validate ───────────────────────────────────────────────
    print(f"\n[7/9] Validating...")
    validation = validate(scenarios_text, methods_text, existing_steps, story_id)
    print_report(validation)
    if not validation["ok"]:
        print("  ❌ Validation failed — aborting write")
        return {"ok": False, "error": "Validation failed", "validation": validation}

    # ── STEP 8: Write to codebase ──────────────────────────────────────
    print(f"\n[8/9] Writing to codebase{'  [DRY RUN]' if dry_run else ''}...")
    modified_files = []

    # Get new imports
    existing_imports = []
    if Path(stepdef_file).exists():
        stepdef_content = Path(stepdef_file).read_text()
        existing_imports = [
            line.strip() for line in stepdef_content.split("\n")
            if line.strip().startswith("import ")
        ]
    new_imports = generate_imports_needed(module, methods_text, existing_imports)

    if mode == "append":
        # Write scenarios
        feat_result = append_to_feature(feature_file, scenarios_text, story_id, dry_run)
        if feat_result["ok"]:
            print(f"  ✅ Feature: +{feat_result['scenarios_added']} scenarios → {Path(feature_file).name}")
            modified_files.append({
                "path": feature_file,
                "content": Path(feature_file).read_text() if not dry_run else "...",
                "action": "append",
                "description": f"+{feat_result['scenarios_added']} scenarios",
            })
        else:
            print(f"  ❌ Feature write failed: {feat_result.get('error')}")

        # Write step methods
        sd_result = append_to_stepdef(stepdef_file, methods_text, new_imports, story_id, dry_run)
        if sd_result["ok"]:
            print(f"  ✅ StepDef: +{sd_result['methods_added']} methods → {Path(stepdef_file).name}")
            modified_files.append({
                "path": stepdef_file,
                "content": Path(stepdef_file).read_text() if not dry_run else "...",
                "action": "append",
                "description": f"+{sd_result['methods_added']} step methods",
            })
        else:
            print(f"  ❌ StepDef write failed: {sd_result.get('error')}")

    else:  # create
        feature_name = story_name
        feat_result = create_feature_file(feature_file, feature_name, scenarios_text, story_id, dry_run)
        if feat_result["ok"]:
            print(f"  ✅ NEW Feature file: {Path(feature_file).name}")

        sd_result = create_stepdef_file(
            stepdef_file,
            resolve_info["java_package"],
            resolve_info["stepdef_class"],
            Path(feature_file).name,
            methods_text,
            new_imports,
            dry_run=dry_run,
        )
        if sd_result["ok"]:
            print(f"  ✅ NEW StepDef: {Path(stepdef_file).name}")

    # ── STEP 9: Raise PR ───────────────────────────────────────────────
    pr_url = None
    if not no_pr and modified_files:
        print(f"\n[9/9] Raising GitHub PR{'  [DRY RUN]' if dry_run else ''}...")
        pr_result = create_pr(
            story_id=story_id,
            story_title=story_name,
            module=module,
            modified_files=modified_files,
            scenarios_text=scenarios_text,
            acceptance_criteria=acs,
            dry_run=dry_run,
        )
        if pr_result["ok"]:
            pr_url = pr_result["pr_url"]
            print(f"  ✅ PR: {pr_url}")
        else:
            print(f"  ⚠ PR creation failed: {pr_result.get('error')}")
            print("    (Set GITHUB_REPO in config.env or env var)")
    elif no_pr:
        print(f"\n[9/9] Skipping PR (--no-pr)")

    # ── Summary ────────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"✅ Done: {story_id} — {story_name}")
    print(f"   Module   : {module}")
    print(f"   Mode     : {mode}")
    print(f"   Scenarios: {scenarios_text.count('Scenario:')}")
    print(f"   PR       : {pr_url or '(not raised)'}")
    print(f"{'='*60}\n")

    return {
        "ok": True,
        "story_id": story_id,
        "story_name": story_name,
        "module": module,
        "mode": mode,
        "scenarios": scenarios_text.count("Scenario:"),
        "pr_url": pr_url,
        "validation": validation,
    }


def run_auto(dry_run=False, no_pr=False, limit=5):
    """Discover new Automated Test stories and process them."""
    print(f"\n🔎 Auto-discovering new Automated Test stories (limit={limit})...")
    client = default_client()
    stories = client.find_stories_without_test_coverage()

    if not stories:
        print("  No stories found without test coverage.")
        return

    print(f"  Found {len(stories)} candidates:")
    for s in stories[:limit]:
        print(f"    - {s.get('BusinessID')}: {s.get('Name')}")

    for story in stories[:limit]:
        story_id = story.get("BusinessID")
        if story_id:
            run_story(story_id, dry_run=dry_run, no_pr=no_pr)


def list_stories():
    """List Automated Test stories available."""
    client = default_client()
    stories = client.find_automated_test_stories()
    print(f"\n📋 Automated Test Stories ({len(stories)} found):\n")
    for s in stories:
        sid = s.get("BusinessID", "?")
        name = s.get("Name", "?")
        status = s.get("Status", "?")
        cov = s.get("TestCoverage", "")
        covered = "✅" if cov else "  "
        print(f"  {covered} {sid:12s} [{status:18s}] {name}")


def main():
    parser = argparse.ArgumentParser(
        description="Automated Test Agent — generate Cucumber BDD tests from Agile stories"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--story", metavar="STORY_ID",
                       help="Process a specific story (e.g. US-12345)")
    group.add_argument("--auto", action="store_true",
                       help="Auto-discover and process new testing stories")
    group.add_argument("--list", action="store_true",
                       help="List available Automated Test stories")

    parser.add_argument("--module", metavar="MODULE",
                        help="Force module classification (a module name from agent_config.json)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Preview only — don't write files or raise PR")
    parser.add_argument("--no-pr", action="store_true",
                        help="Skip GitHub PR creation")
    parser.add_argument("--no-story-update", action="store_true",
                        help="Skip updating the Agile story")
    parser.add_argument("--quiet", action="store_true",
                        help="Suppress generated content preview")
    parser.add_argument("--limit", type=int, default=3,
                        help="Max stories to process in --auto mode (default: 3)")

    args = parser.parse_args()

    if args.list:
        list_stories()
    elif args.story:
        result = run_story(
            story_id=args.story,
            force_module=args.module,
            dry_run=args.dry_run,
            no_pr=args.no_pr,
            no_story_update=args.no_story_update,
            verbose=not args.quiet,
        )
        sys.exit(0 if result["ok"] else 1)
    elif args.auto:
        run_auto(dry_run=args.dry_run, no_pr=args.no_pr, limit=args.limit)


if __name__ == "__main__":
    main()
