#!/usr/bin/env python3
"""
pr_creator.py — Creates a GitHub PR using the REST API directly (no gh CLI).

Flow:
  1. Get default branch (main/master)
  2. Create a new branch from default branch HEAD
  3. Commit each modified file
  4. Open a pull request
  5. Return PR URL
"""
import json
import os
import base64
import urllib.request
import urllib.error
from pathlib import Path

from core import config
from core.rag.context import pr_section

GITHUB_API = "https://api.github.com"


def _get_token() -> str:
    """GitHub token — $GITHUB_TOKEN / github.token_env, else the GitHub Copilot OAuth token."""
    t = config.github_token()
    if t:
        return t
    # The Copilot CLI's GitHub OAuth token also works with the REST API (same account only)
    from core.llm import _copilot_cli_token
    token = _copilot_cli_token()
    if not token:
        raise RuntimeError("No GitHub token — set GITHUB_TOKEN")
    return token


def _get_repo() -> str:
    repo = config.github_repo()
    return "" if repo == "your-org/your-repo" else repo


def _repo_relative(path: str) -> str:
    """Convert an absolute local path into a path relative to the repository root."""
    p = Path(path)
    try:
        return p.resolve().relative_to(config.repo_root().resolve()).as_posix()
    except ValueError:
        return p.as_posix().lstrip("/")


def _github_request(method: str, path: str, body: dict = None) -> dict:
    url = f"{GITHUB_API}{path}"
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(
        url, data,
        headers={
            "Authorization": f"Bearer {_get_token()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "automated-test-agent/1.0",
        },
        method=method,
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())


def _get_default_branch(repo: str) -> tuple[str, str]:
    """Returns (branch_name, sha) for the default branch."""
    info = _github_request("GET", f"/repos/{repo}")
    branch = info["default_branch"]
    ref = _github_request("GET", f"/repos/{repo}/git/ref/heads/{branch}")
    sha = ref["object"]["sha"]
    return branch, sha


def _create_branch(repo: str, branch_name: str, from_sha: str) -> str:
    """Create a new branch. Returns sha."""
    result = _github_request("POST", f"/repos/{repo}/git/refs", {
        "ref": f"refs/heads/{branch_name}",
        "sha": from_sha,
    })
    return result["object"]["sha"]


def _get_file_sha(repo: str, file_path: str, branch: str) -> str | None:
    """Get SHA of an existing file (needed for update). Returns None if file doesn't exist."""
    try:
        result = _github_request("GET", f"/repos/{repo}/contents/{file_path}?ref={branch}")
        return result.get("sha")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def _commit_file(repo: str, file_path: str, content: str, branch: str,
                 message: str, existing_sha: str = None) -> dict:
    """Create or update a single file in the repo."""
    body = {
        "message": message,
        "content": base64.b64encode(content.encode()).decode(),
        "branch": branch,
    }
    if existing_sha:
        body["sha"] = existing_sha

    norm_path = _repo_relative(file_path)

    return _github_request("PUT", f"/repos/{repo}/contents/{norm_path}", body)


def create_pr(story_id: str, story_title: str, module: str,
              modified_files: list[dict], scenarios_text: str,
              acceptance_criteria: list[str], dry_run=False, story_url: str = "",
              verification: str = "", design_sources: list = None) -> dict:
    """
    Full PR creation flow.

    Args:
        story_id: e.g. "US-12345"
        story_title: human-readable story name
        module: module name from agent_config.json
        modified_files: list of dicts with keys:
          - path: absolute local path
          - content: new full content of the file
          - action: "append" or "create"
          - description: e.g. "+3 scenarios"
        scenarios_text: Gherkin text of new scenarios (for PR body)
        acceptance_criteria: list of AC strings
        dry_run: if True, skip actual API calls
        design_sources: design passages cited by the generated scenarios (stage 5, RAG)

    Returns:
        {ok: bool, pr_url: str, branch: str, error: str}
    """
    repo = _get_repo()
    if not repo or repo == "your-org/your-repo":
        return {
            "ok": False,
            "error": "GITHUB_REPO not configured. Set github.repo in agent_config.json or the GITHUB_REPO env var.",
            "pr_url": None,
        }

    # Generate branch name
    slug = story_title.lower()
    slug = "".join(c if c.isalnum() or c == "-" else "-" for c in slug)
    slug = slug[:50].strip("-")
    branch_name = f"test/{story_id.lower()}-{slug}"

    if dry_run:
        print(f"[DRY RUN] Would create branch: {branch_name}")
        for f in modified_files:
            print(f"[DRY RUN] Would commit: {f['path']} ({f.get('description','')})")
        print(f"[DRY RUN] Would open PR: test: {story_id} — {story_title}")
        return {
            "ok": True,
            "pr_url": "https://github.com/DRY-RUN/PR",
            "branch": branch_name,
            "dry_run": True,
        }

    try:
        # 1. Get default branch
        default_branch, head_sha = _get_default_branch(repo)
        print(f"  Default branch: {default_branch} @ {head_sha[:8]}")

        # 2. Create test branch
        _create_branch(repo, branch_name, head_sha)
        print(f"  Created branch: {branch_name}")

        # 3. Commit each file
        committed = []
        for file_info in modified_files:
            local_path = file_info["path"]
            content = file_info["content"]

            # Get existing SHA (needed for update)
            repo_path = _repo_relative(local_path)

            existing_sha = _get_file_sha(repo, repo_path, default_branch)
            commit_msg = f"test: {story_id} — {file_info.get('description', 'update')}"
            _commit_file(repo, local_path, content, branch_name, commit_msg, existing_sha)
            committed.append(repo_path)
            print(f"  Committed: {repo_path}")

        # 4. Build PR body
        pr_body = _build_pr_body(
            story_id, story_title, module, modified_files, scenarios_text, acceptance_criteria, story_url, verification,
            pr_section(design_sources or [], repo, default_branch)
        )

        # 5. Open PR
        pr = _github_request("POST", f"/repos/{repo}/pulls", {
            "title": f"test: {story_id} — {story_title}",
            "body": pr_body,
            "head": branch_name,
            "base": default_branch,
        })
        pr_url = pr["html_url"]
        print(f"  PR created: {pr_url}")

        return {
            "ok": True,
            "pr_url": pr_url,
            "branch": branch_name,
            "committed_files": committed,
        }

    except Exception as e:
        return {"ok": False, "error": str(e), "pr_url": None}


def _build_pr_body(story_id, story_title, module, modified_files,
                   scenarios_text, acceptance_criteria, story_url: str = "",
                   verification: str = "", design_section: str = "") -> str:
    scenario_names = []
    for line in scenarios_text.split("\n"):
        stripped = line.strip()
        if stripped.startswith("Scenario:"):
            scenario_names.append("- " + stripped[len("Scenario:"):].strip())

    ac_list = "\n".join(f"- {ac}" for ac in acceptance_criteria) if acceptance_criteria else "_(see story)_"

    file_table = "| File | Action | Details |\n|------|--------|---------|"
    for f in modified_files:
        name = Path(f["path"]).name
        file_table += f"\n| `{_repo_relative(f['path'])}` | {f.get('action','update').upper()} | {f.get('description','')} |"

    scenarios_list = "\n".join(scenario_names) if scenario_names else "_(see feature file)_"

    return f"""## Test Coverage for {story_id} — {story_title}

**Module:** `{module}`{f"  ·  **Story:** {story_url}" if story_url.startswith("http") else ""}
**Run locally:** `./gradlew test -Dtags="@{story_id}"`

### Files Changed
{file_table}

### New Scenarios
{scenarios_list}

### Acceptance Criteria Covered
{ac_list}
{f"""
### Verification
{verification}
""" if verification else ""}{f"""
{design_section}
""" if design_section else ""}
---
_Auto-generated by Automated Test Agent_
"""


if __name__ == "__main__":
    print("PR creator loaded OK")
    repo = _get_repo()
    print(f"Configured repo: {repo or '(not set)'}")
