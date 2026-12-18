#!/usr/bin/env python3
"""
agent.py — Automated Test Agent entry point.

Usage:
  python3 agent.py --list
  python3 agent.py --story STORY-101 --no-pr
  python3 agent.py --story GH-3 --dry-run
  python3 agent.py --story STORY-104 --module users
  python3 agent.py --auto --limit 2
  python3 agent.py --story GH-1 --no-pr --rag-debug     # show the retrieved design context
  python3 agent.py --story GH-1 --no-pr --no-rag        # skill files only (baseline)

This is the orchestrator. For one story it runs:
  1. Fetch the story from its tracker (local JSON, GitHub Issues, Jira or MCP)
  2. Classify the test module
  3. Resolve the feature file (APPEND vs CREATE)
  4. Load the step catalog (module + shared steps)
  5. Retrieve design context            (RAG over the design documents; --no-rag to skip)
  6. Generate Gherkin scenarios         (LLM, guided by the skill files + design context)
  7. Generate Java step methods         (LLM)
  8. Validate — dedupe, coverage check, one self-repair pass for missing steps
  9. Write to the local test codebase, optionally run the scenarios (--verify), raise a PR (--no-pr to skip)
 10. Update the story with the result   (--no-story-update to skip)
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

# Make sure core/ is importable
sys.path.insert(0, str(Path(__file__).parent))

from core import llm
from core.story_fetcher import all_clients, client_for
from core.module_classifier import classify_module
from core.feature_resolver import resolve
from core.step_catalog import StepCatalog
from core.generator import generate_scenarios, generate_stepdef_methods, generate_imports_needed
from core.validator import validate, print_report, remove_duplicate_methods, extract_step_patterns, step_reuse
from core.writer import append_to_feature, create_feature_file, append_to_stepdef, create_stepdef_file
from core.pr_creator import create_pr
from core.verifier import verify_story, print_verification
from core import config
from core import rag
from core.rag.context import DesignContext, pr_section


def _keyword_of(step_text: str, gherkin: str) -> str:
    """Original Given/When/Then keyword of a step (And/But inherit the previous one)."""
    last = "Given"
    for line in gherkin.split("\n"):
        words = line.strip().split(" ", 1)
        if words[0] in ("Given", "When", "Then"):
            last = words[0]
        if len(words) == 2 and words[0] in ("Given", "When", "Then", "And", "But") and words[1].strip() == step_text:
            return last
    return last


def run_story(story_id: str, force_module: str = None,
              dry_run: bool = False, no_pr: bool = False,
              no_story_update: bool = False, verbose: bool = True, verify: bool = False,
              use_rag: bool = True, rag_debug: bool = False) -> dict:
    """
    Full end-to-end flow for a single story.
    Returns a result dict (also used by the evaluation harness, see "metrics" and "rag").
    """
    run_started = time.time()
    llm.reset_usage()
    timings = {}
    metrics = {"timings": timings, "llm": llm.USAGE}

    def tick(name, since):
        timings[name] = round(time.time() - since, 2)
    print(f"\n{'='*60}")
    print(f"🔍 Automated Test Agent — Processing: {story_id}")
    print(f"{'='*60}")

    print(f"\n[1/10] Fetching story {story_id}...")
    # Auto-select tracker based on story ID format
    client = client_for(story_id)
    print(f"  Tracker : {client.name} ({client.type})")
    print(f"  LLM     : {llm.describe()}")
    try:
        story = client.get_story_details(story_id)
    except Exception as e:
        print(f"  ❌ {e}")
        return {"ok": False, "error": f"Story not found: {story_id} ({e})"}
    story_id = story.get("BusinessID", story_id)

    story_name = story.get("Name", "")
    story_desc = story.get("Description", "")
    acs = story.get("acceptance_criteria", [])
    print(f"  ✅ {story_name}")
    print(f"  ACs: {len(acs)}")

    # ── STEP 2: Classify module ────────────────────────────────────────
    print(f"\n[2/10] Classifying module...")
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
    print(f"\n[3/10] Resolving feature file for module '{module}'...")
    combined_text = f"{story_name} {story_desc}"
    resolve_info = resolve(module, combined_text, story_id)

    mode = resolve_info["mode"]
    feature_file = resolve_info["feature_file"]
    stepdef_file = resolve_info["stepdef_file"]
    print(f"  Mode     : {'APPEND to existing' if mode == 'append' else 'CREATE new file'}")
    print(f"  Feature  : {Path(feature_file).name}")
    print(f"  StepDef  : {Path(stepdef_file).name}")

    # ── STEP 4: Load step catalog ──────────────────────────────────────
    print(f"\n[4/10] Loading step catalog...")
    catalog = StepCatalog(refresh=True)
    existing_steps = catalog.get_module_steps(module, include_shared=True)
    all_steps = catalog.all_steps()
    print(f"  Reusable steps for {module} (incl. shared): {len(existing_steps)} · whole suite: {len(all_steps)}")

    # ── STEP 5: Retrieve design context (RAG) ──────────────────────────
    print(f"\n[5/10] Retrieving design context...")
    t = time.time()
    if use_rag:
        design = rag.build_context(story_name, story_desc, acs, module)
        idx = design.stats.get("index", {})
        if idx:
            refreshed = idx.get("changed_files", 0)
            print(f"  Index   : {idx.get('chunks', 0)} chunks from {idx.get('documents', 0)} documents "
                  f"({design.mode}{f', refreshed {refreshed} file(s)' if refreshed else ''})")
        for w in design.warnings:
            print(f"  ⚠ {w}")
        for p in design.passages:
            print(f"  {p.label} {p.score:.3f} {p.chunk.doc} › {p.chunk.section.split(' › ', 1)[-1]}")
        if not design.passages:
            print("  No design context — continuing with the skill files only")
        if rag_debug and design.passages:
            print("\n" + design.gherkin_block() + "\n")
    else:
        design = DesignContext(mode="off")
        print("  Skipped (--no-rag) — skill files only")
    tick("rag", t)

    # ── STEP 6: Generate scenarios ──────────────────────────────────────
    print(f"\n[6/10] Generating Gherkin scenarios...")
    t = time.time()
    try:
        raw_scenarios = generate_scenarios(story, module, resolve_info, existing_steps,
                                           design_context=design.gherkin_block())
        scenarios_text, citation_warnings = design.apply_citations(raw_scenarios)
        metrics["citations"] = design.citation_stats(raw_scenarios)
        scenario_count = scenarios_text.count("Scenario:")
        print(f"  Generated {scenario_count} scenarios")
        if design.passages:
            print(f"  Design sources cited: {', '.join(design.cited) or 'none'}")
        for w in citation_warnings:
            print(f"  ⚠ {w}")
        if verbose:
            print("\n" + scenarios_text[:1000] + ("..." if len(scenarios_text) > 1000 else ""))
    except Exception as e:
        return {"ok": False, "error": f"Scenario generation failed: {e}", "rag": design.to_dict()}
    tick("scenarios", t)

    # ── STEP 7: Generate step methods ──────────────────────────────────
    print(f"\n[7/10] Generating Java step methods...")
    t = time.time()
    try:
        methods_text = generate_stepdef_methods(
            story, module, resolve_info, scenarios_text, existing_steps,
            design_context=design.prompt_block
        )
        method_count = methods_text.count("@Given") + methods_text.count("@When") + \
                       methods_text.count("@Then") + methods_text.count("@And")
        print(f"  Generated {method_count} step methods")
        if verbose:
            print("\n" + methods_text[:1000] + ("..." if len(methods_text) > 1000 else ""))
    except Exception as e:
        return {"ok": False, "error": f"Method generation failed: {e}", "rag": design.to_dict()}
    tick("java", t)

    # ── STEP 8: Validate (dedupe + one self-repair pass) ───────────────
    print(f"\n[8/10] Validating...")
    t = time.time()
    methods_text, removed = remove_duplicate_methods(methods_text, all_steps)
    if removed:
        print(f"  Removed {len(removed)} generated method(s) that already exist: {removed}")
    validation = validate(scenarios_text, methods_text, existing_steps, story_id, all_steps)
    metrics["first_pass_ok"] = validation["ok"]
    metrics["uncovered_before_repair"] = len(validation["uncovered_steps"])
    metrics["duplicates_before_repair"] = len(validation["duplicate_steps"])
    metrics["reuse"] = step_reuse(scenarios_text, list(dict.fromkeys(all_steps + existing_steps)))
    metrics["repaired"] = False
    if validation["uncovered_steps"] and not validation["duplicate_steps"]:
        missing = validation["uncovered_steps"]
        print(f"  {len(missing)} step(s) have no Java method — asking the LLM to repair...")
        try:
            extra = generate_stepdef_methods(
                story, module, resolve_info,
                "  Scenario: steps still missing an implementation\n" + "\n".join(
                    f"    {_keyword_of(m, scenarios_text)} {m}" for m in missing),
                existing_steps + extract_step_patterns(methods_text),
                design_context=design.prompt_block,
            )
            metrics["repaired"] = True
            methods_text, _ = remove_duplicate_methods(methods_text.rstrip() + "\n\n" + extra, all_steps)
            validation = validate(scenarios_text, methods_text, existing_steps, story_id, all_steps)
        except Exception as e:
            print(f"  ⚠ Repair attempt failed: {e}")
    for w in citation_warnings:
        validation["warnings"].append(w)
    print_report(validation)
    tick("validate", t)
    metrics["validation_ok"] = validation["ok"]
    if not validation["ok"]:
        print("  ❌ Validation failed — aborting write")
        metrics["seconds"] = round(time.time() - run_started, 2)
        return {"ok": False, "error": "Validation failed", "story_id": story_id, "module": module,
                "validation": validation, "rag": design.to_dict(), "metrics": metrics,
                "scenarios": scenarios_text.count("Scenario:"), "gherkin": scenarios_text}

    # ── STEP 9: Write to codebase, verify, raise PR ────────────────────
    print(f"\n[9/10] Writing to codebase{'  [DRY RUN]' if dry_run else ''}...")
    modified_files = []

    # Get new imports
    existing_imports = []
    if Path(stepdef_file).exists():
        stepdef_content = Path(stepdef_file).read_text()
        existing_imports = [
            line.strip() for line in stepdef_content.split("\n")
            if line.strip().startswith("import ")
        ]
    new_imports = generate_imports_needed(module, methods_text, existing_imports,
                                          resolve_info.get("java_package", ""))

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
        feat_result = create_feature_file(feature_file, feature_name, scenarios_text, story_id, dry_run,
                                          feature_tags=[f"@{module}"])
        if feat_result["ok"]:
            print(f"  ✅ NEW Feature file: {Path(feature_file).name}")
            modified_files.append({
                "path": feature_file,
                "content": Path(feature_file).read_text() if not dry_run else "...",
                "action": "create",
                "description": f"{feat_result['scenarios_added']} scenarios",
            })
        else:
            print(f"  ❌ Feature write failed: {feat_result.get('error')}")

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
            modified_files.append({
                "path": stepdef_file,
                "content": Path(stepdef_file).read_text() if not dry_run else "...",
                "action": "create",
                "description": f"{sd_result['methods_added']} step methods",
            })
        else:
            print(f"  ❌ StepDef write failed: {sd_result.get('error')}")

    # ── Optional: run the generated scenarios (--verify) ─────────────
    verification = None
    if verify and not dry_run and modified_files:
        print(f"\n[9/10] Running the generated scenarios (@{story_id})...")
        t = time.time()
        verification = verify_story(story_id)
        print_verification(verification)
        tick("verify", t)
    verification_text = (verification or {}).get("summary") or (verification or {}).get("error", "")

    design_sources = design.sources()

    # ── Raise PR ───────────────────────────────────────────────────────
    pr_url = None
    if not no_pr and modified_files:
        print(f"\n[9/10] Raising GitHub PR{'  [DRY RUN]' if dry_run else ''}...")
        pr_result = create_pr(
            story_id=story_id,
            story_title=story_name,
            module=module,
            modified_files=modified_files,
            scenarios_text=scenarios_text,
            acceptance_criteria=acs,
            dry_run=dry_run,
            story_url=story.get("URL", ""),
            verification=verification_text,
            design_sources=design_sources,
        )
        if pr_result["ok"]:
            pr_url = pr_result["pr_url"]
            print(f"  ✅ PR: {pr_url}")
        else:
            print(f"  ⚠ PR creation failed: {pr_result.get('error')}")
            print("    (Check github.repo in agent_config.json and GITHUB_TOKEN)")
    elif no_pr:
        print(f"\n[9/10] Skipping PR (--no-pr)")

    # ── STEP 10: Update the story ──────────────────────────────────────
    story_update = None
    if no_story_update or dry_run:
        print(f"\n[10/10] Skipping story update ({'--dry-run' if dry_run else '--no-story-update'})")
    elif modified_files:
        print(f"\n[10/10] Updating story {story_id} in {client.name}...")
        feature_rel = str(Path(feature_file).relative_to(config.repo_root())) \
            if Path(feature_file).is_relative_to(config.repo_root()) else feature_file
        try:
            story_update = client.record_test_coverage(story_id, {
                "module": module, "mode": mode, "scenarios": scenarios_text.count("Scenario"),
                "feature_file": feature_rel, "pr_url": pr_url, "verification": verification_text,
                "design_sources": design_sources,
            })
            if story_update.get("ok"):
                print(f"  ✅ Story updated → {story_update.get('where')}")
        except Exception as e:
            print(f"  ⚠ Story update failed: {e}")

    # ── Summary ────────────────────────────────────────────────────────
    print(f"\n{'='*60}")
    print(f"✅ Done: {story_id} — {story_name}")
    print(f"   Module   : {module}")
    print(f"   Mode     : {mode}")
    print(f"   Scenarios: {scenarios_text.count('Scenario:')}")
    print(f"   PR       : {pr_url or '(not raised)'}")
    if verification_text:
        print(f"   Verified : {verification_text}")
    if design_sources:
        print("   Sources  : " + "; ".join(f"{d['doc']} › {d['section']}" for d in design_sources))
    print(f"{'='*60}\n")
    metrics["seconds"] = round(time.time() - run_started, 2)

    return {
        "ok": True,
        "story_id": story_id,
        "story_name": story_name,
        "module": module,
        "mode": mode,
        "scenarios": scenarios_text.count("Scenario:"),
        "pr_url": pr_url,
        "story_url": story.get("URL", ""),
        "feature_file": feature_file,
        "stepdef_file": stepdef_file,
        "story_updated": bool(story_update and story_update.get("ok")),
        "verification": verification,
        "validation": validation,
        "design_sources": design_sources,
        "rag": design.to_dict(),
        "metrics": metrics,
        "gherkin": scenarios_text,
    }


def run_auto(dry_run=False, no_pr=False, limit=5, no_story_update=False, verify=False, use_rag=True):
    """Discover testing stories without coverage in every tracker and process them."""
    print(f"\n🔎 Auto-discovering testing stories without coverage (limit={limit})...")
    candidates = []
    for client in all_clients():
        try:
            found = client.find_stories_without_test_coverage()
        except Exception as e:
            print(f"  ⚠ {client.name}: {e}")
            continue
        print(f"  {client.name}: {len(found)} candidate(s)")
        candidates.extend(found)

    if not candidates:
        print("  No stories found without test coverage.")
        return []

    for s in candidates[:limit]:
        print(f"    - {s.get('BusinessID')}: {s.get('Name')}")

    results = []
    for story in candidates[:limit]:
        story_id = story.get("BusinessID")
        if story_id:
            results.append(run_story(story_id, dry_run=dry_run, no_pr=no_pr,
                                     no_story_update=no_story_update, verify=verify, use_rag=use_rag))
    return results


def list_stories():
    """List testing stories from every configured tracker."""
    for client in all_clients():
        try:
            stories = client.find_automated_test_stories()
        except Exception as e:
            print(f"\n⚠ {client.name}: {e}")
            continue
        print(f"\n📋 {client.name} — {len(stories)} testing stories:\n")
        for s in stories:
            sid = s.get("BusinessID", "?")
            covered = "✅" if s.get("TestCoverage") else "  "
            print(f"  {covered} {sid:12s} [{str(s.get('Status', '?')):10s}] {s.get('Name', '?')}")


def main():
    parser = argparse.ArgumentParser(
        description="Automated Test Agent — generate Cucumber BDD tests from Agile stories"
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--story", metavar="STORY_ID",
                       help="Process a specific story (e.g. STORY-101, GH-3, PROJ-42)")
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
    parser.add_argument("--verify", action="store_true",
                        help="After writing, run the story's scenarios (verify.command) and report the result")
    parser.add_argument("--no-rag", action="store_true",
                        help="Do not retrieve design context (skill files only — the evaluation baseline)")
    parser.add_argument("--rag-debug", action="store_true",
                        help="Print the full design-context block that is added to the prompts")
    parser.add_argument("--json-out", metavar="FILE",
                        help="Write the result dict (incl. metrics) to FILE as JSON")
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
            verify=args.verify,
            use_rag=not args.no_rag,
            rag_debug=args.rag_debug,
        )
        if args.json_out:
            Path(args.json_out).write_text(json.dumps(result, indent=2, default=str))
        if not result["ok"]:
            print(f"\n❌ {result.get('error')}")
        sys.exit(0 if result["ok"] else 1)
    elif args.auto:
        run_auto(dry_run=args.dry_run, no_pr=args.no_pr, limit=args.limit,
                 no_story_update=args.no_story_update, verify=args.verify, use_rag=not args.no_rag)


if __name__ == "__main__":
    main()
