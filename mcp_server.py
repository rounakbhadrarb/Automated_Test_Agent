#!/usr/bin/env python3
"""
mcp_server.py — MCP (Model Context Protocol) server for the Automated Test Agent.

Uses the official 'mcp' Python SDK for reliable protocol handling.

Usage (standalone test):
    python3 mcp_server.py

Configuration (.mcp.json in project root):
    {
      "mcpServers": {
        "automated-test-agent": {
          "command": "python3",
          "args": ["-u", "/path/to/Automated_Test_Agent/mcp_server.py"]
        }
      }
    }
"""

import io
import sys
import traceback
from pathlib import Path

# Ensure the agent root is on the import path
AGENT_ROOT = Path(__file__).parent
sys.path.insert(0, str(AGENT_ROOT))

from mcp.server.fastmcp import FastMCP

from core.story_fetcher import client_for, default_client
from core.module_classifier import classify_module
from core.step_catalog import StepCatalog
from agent import run_story, run_auto

# ── Create MCP server ─────────────────────────────────────────────────────────

mcp = FastMCP("automated-test-agent")


# ── Helpers ────────────────────────────────────────────────────────────────────

def _capture_stdout(func, *args, **kwargs):
    """Run func while capturing its stdout prints, return (result, captured_text)."""
    old_stdout = sys.stdout
    sys.stdout = captured = io.StringIO()
    try:
        result = func(*args, **kwargs)
    finally:
        sys.stdout = old_stdout
    return result, captured.getvalue()


# ── Tool definitions ───────────────────────────────────────────────────────────

@mcp.tool()
def list_stories() -> str:
    """List the Automated Test stories from the Agile tracker that are available
    for test generation. Shows story ID, name, status, and whether tests
    already exist."""
    client = default_client()
    stories = client.find_automated_test_stories()
    lines = [f"📋 Automated Test Stories ({len(stories)} found):\n"]
    for s in stories:
        sid = s.get("BusinessID", "?")
        name = s.get("Name", "?")
        status = s.get("Status", "?")
        cov = s.get("TestCoverage", "")
        covered = "✅" if cov else "  "
        lines.append(f"  {covered} {sid:12s} [{status:18s}] {name}")
    return "\n".join(lines)


@mcp.tool()
def generate_tests(story_id: str, module: str = None,
                   dry_run: bool = False, no_pr: bool = False) -> str:
    """Generate Cucumber BDD tests (.feature + Java StepDef) for a given
    Agile story. Fetches the story, classifies the test module, generates
    Gherkin scenarios and Java step methods, validates them, writes to the
    codebase, and optionally raises a GitHub PR.

    Args:
        story_id: The Agile story ID (e.g. 'US-12345').
        module: Force a specific module classification instead of auto-detect.
                Valid values are the module names in agent_config.json.
        dry_run: If true, preview only — no files are written and no PR is raised.
        no_pr: If true, skip GitHub PR creation (files are written locally only).
    """
    result, output = _capture_stdout(
        run_story,
        story_id=story_id,
        force_module=module,
        dry_run=dry_run,
        no_pr=no_pr,
        verbose=True,
    )

    summary_parts = [output]
    if result.get("ok"):
        summary_parts.append(f"\n✅ Success: {result.get('story_name', story_id)}")
        summary_parts.append(f"   Module    : {result.get('module')}")
        summary_parts.append(f"   Mode      : {result.get('mode')}")
        summary_parts.append(f"   Scenarios : {result.get('scenarios')}")
        if result.get("pr_url"):
            summary_parts.append(f"   PR        : {result['pr_url']}")
    else:
        summary_parts.append(f"\n❌ Failed: {result.get('error', 'Unknown error')}")

    return "\n".join(summary_parts)


@mcp.tool()
def get_story_details(story_id: str) -> str:
    """Fetch full details of an Agile story including name, description,
    acceptance criteria, and status. The tracker is chosen from the story ID
    format (see "trackers" in agent_config.json).

    Args:
        story_id: The story ID (e.g. 'US-12345').
    """
    client = client_for(story_id)

    story = client.get_story_details(story_id)
    if not story:
        return f"❌ Story {story_id} not found."

    lines = [
        f"📖 Story: {story.get('Name', '?')}",
        f"   ID     : {story_id}",
        f"   Status : {story.get('Status', '?')}",
        f"   Description: {story.get('Description', 'N/A')}",
    ]
    acs = story.get("acceptance_criteria", [])
    if acs:
        lines.append(f"\n   Acceptance Criteria ({len(acs)}):")
        for i, ac in enumerate(acs, 1):
            lines.append(f"     {i}. {ac}")
    return "\n".join(lines)


@mcp.tool()
def classify_story_module(story_id: str) -> str:
    """Classify which test module a story belongs to based on its
    content. Returns module names configured in agent_config.json.

    Args:
        story_id: The story ID to classify.
    """
    client = client_for(story_id)

    story = client.get_story_details(story_id)
    if not story:
        return f"❌ Story {story_id} not found."

    _, output = _capture_stdout(classify_module, story, verbose=True)
    modules = classify_module(story, verbose=False)
    return f"Module classification for {story_id}: {', '.join(modules)}\n\n{output}"


@mcp.tool()
def refresh_step_catalog() -> str:
    """Rebuild the step catalog by scanning all existing @Given/@When/@Then
    step definitions from the local codebase. Run this after pulling new
    changes to ensure the agent knows about all existing steps."""
    catalog = StepCatalog(refresh=True)
    total = sum(len(v.get("steps", [])) for v in catalog._data.values())
    classes = len(catalog._data)
    lines = [f"✅ Step catalog refreshed — {classes} StepDef classes, {total} steps total\n"]
    for cls, info in catalog._data.items():
        n = len(info.get("steps", []))
        mod = info.get("module", "?")
        lines.append(f"  {cls:45s} {n:3d} steps  ({mod})")
    return "\n".join(lines)


@mcp.tool()
def auto_discover(dry_run: bool = True, limit: int = 3) -> str:
    """Automatically discover Agile stories that don't have test coverage
    yet and generate tests for them.

    Args:
        dry_run: If true, preview only. Defaults to true.
        limit: Maximum number of stories to process. Defaults to 3.
    """
    _, output = _capture_stdout(run_auto, dry_run=dry_run, no_pr=dry_run, limit=limit)
    return output


# ── Entry point ────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    mcp.run(transport="stdio")
