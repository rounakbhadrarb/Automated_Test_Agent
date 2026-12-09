#!/usr/bin/env python3
"""
story_fetcher.py — Generic MCP client for an Agile story tracker.

Every tracker is described in the "trackers" section of agent_config.json:
  - url            MCP endpoint (streamable HTTP)
  - id_pattern     regex used to route a story ID to this tracker
  - get_story      tool name / argument used to fetch one story
  - fields         mapping from tracker field names to the agent's story dict
  - search         (optional) tool + arguments used to discover testing stories

client_for(story_id) picks the first tracker whose id_pattern matches.
"""
import json
import os
import re
import urllib.error
import urllib.request
from datetime import datetime, timezone

from core import config

COPILOT_CFG = os.path.expanduser("~/.copilot/config.json")


def _get_token():
    token = os.environ.get("TRACKER_TOKEN")
    if token:
        return token
    with open(COPILOT_CFG) as f:
        lines = [l for l in f if not l.strip().startswith("//")]
        cfg = json.loads("".join(lines))
    tokens = cfg.get("copilotTokens", {})
    if not tokens:
        raise RuntimeError("No token found — set TRACKER_TOKEN or sign in to GitHub Copilot")
    return list(tokens.values())[0]


def _first(result, list_key: str = None):
    """Unwrap the first record from a list / {key: [...]} / plain dict response."""
    if isinstance(result, list):
        return result[0] if result else None
    if isinstance(result, dict):
        for key in filter(None, [list_key, "results", "data"]):
            if isinstance(result.get(key), list):
                return result[key][0] if result[key] else None
        return result or None
    return None


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", " ", text or "").strip()


class StoryClient:
    """Stateful MCP client — maintains one session per instance."""

    def __init__(self, tracker: dict):
        self.tracker = tracker
        self.name = tracker.get("name", tracker.get("url", "tracker"))
        self._base_url = tracker["url"]
        self._token = _get_token()
        self._session_id = None
        self._initialize()

    # ── Internal MCP plumbing ──────────────────────────────────────────────

    def _request(self, method, params=None, req_id=None):
        payload = {"jsonrpc": "2.0", "method": method}
        if req_id is not None:
            payload["id"] = req_id
        if params:
            payload["params"] = params

        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["mcp-session-id"] = self._session_id

        req = urllib.request.Request(
            self._base_url, json.dumps(payload).encode(), headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                sid = resp.headers.get("mcp-session-id", self._session_id)
                if sid:
                    self._session_id = sid
                return self._parse(resp.read().decode())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"MCP HTTP {e.code}: {e.read().decode()[:200]}")

    @staticmethod
    def _parse(raw):
        """Parse SSE or plain JSON response."""
        if raw.startswith("event:"):
            for line in raw.split("\n"):
                if line.startswith("data:"):
                    return json.loads(line[5:].strip())
        if raw.strip():
            return json.loads(raw)
        return {}

    def _initialize(self):
        self._request("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "automated-test-agent", "version": "1.0"},
        }, req_id=1)
        self._request("notifications/initialized")

    def _call_tool(self, tool_name, arguments, req_id=10):
        result = self._request("tools/call", {
            "name": tool_name,
            "arguments": arguments,
        }, req_id=req_id)
        content = result.get("result", {}).get("content", [])
        if content:
            text = content[0].get("text", "")
            try:
                return json.loads(text)
            except Exception:
                return text
        return result

    # ── Public API ─────────────────────────────────────────────────────────

    def get_story_details(self, story_id: str) -> dict:
        """Fetch a story and normalise it into the agent's story dict."""
        spec = self.tracker["get_story"]
        raw = self._call_tool(spec["tool"], {spec.get("id_argument", "storyId"): story_id})
        s = _first(raw, spec.get("result_list_key"))
        if not isinstance(s, dict):
            raise RuntimeError(f"Story {story_id} not found in {self.name}: {str(raw)[:200]}")

        f = {
            "name": "Name", "description": "Description", "status": "Status",
            "category": "Category", "priority": "Priority", "story_points": "StoryPoints",
            "acceptance_criteria": "AcceptanceCriteria", "acceptance_criteria_item_key": "Criteria",
            **self.tracker.get("fields", {}),
        }
        desc = _strip_html(s.get(f["description"], "") or "")

        acs = []
        raw_acs = s.get(f["acceptance_criteria"])
        if isinstance(raw_acs, list):
            for item in raw_acs:
                text = item.get(f["acceptance_criteria_item_key"], "") if isinstance(item, dict) else str(item)
                if text.strip():
                    acs.append(" ".join(_strip_html(text).split()))
        elif isinstance(raw_acs, str) and raw_acs.strip():
            acs = _parse_acs_from_text(_strip_html(raw_acs))
        if not acs and desc:
            acs = _parse_acs_from_text(desc)

        return {
            "BusinessID": story_id,
            "Name": s.get(f["name"], story_id),
            "Description": desc,
            "Status": s.get(f["status"], ""),
            "Category": s.get(f["category"], ""),
            "Priority": s.get(f["priority"], ""),
            "StoryPoints": s.get(f["story_points"]),
            "acceptance_criteria": acs,
            "_raw": s,
        }

    def find_automated_test_stories(self, status_filter=None) -> list:
        """Discover testing stories using the tracker's configured search tool."""
        spec = self.tracker.get("search")
        if not spec:
            return []
        args = dict(spec.get("arguments", {}))
        if status_filter:
            args["status"] = status_filter if isinstance(status_filter, list) else [status_filter]
        result = self._call_tool(spec["tool"], args)
        key = spec.get("result_list_key", "data")
        rows = result.get(key, []) if isinstance(result, dict) else (result if isinstance(result, list) else [])
        id_field = spec.get("id_field", "ID")
        name_field = self.tracker.get("fields", {}).get("name", "Name")
        status_field = self.tracker.get("fields", {}).get("status", "Status")
        cov_field = spec.get("coverage_field", "TestCoverage")
        return [{
            "BusinessID": r.get(id_field, "?"),
            "Name": r.get(name_field, "?"),
            "Status": r.get(status_field, "?"),
            "TestCoverage": r.get(cov_field, "") or "",
        } for r in rows if isinstance(r, dict)]

    def find_stories_without_test_coverage(self) -> list:
        """Open testing stories whose test-coverage field is still empty."""
        spec = self.tracker.get("search", {})
        stories = self.find_automated_test_stories(status_filter=spec.get("open_statuses"))
        return [s for s in stories if not str(s.get("TestCoverage", "")).strip()]

    def post_comment(self, story_id: str, comment: str):
        """
        Story write-back (planned). Prints the note until the tracker exposes a write tool.
        """
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        print(f"  [Story Update] {story_id}: {comment[:120]} ({ts})")
        print(f"  ℹ️  To update the story manually, paste the above into {story_id} in {self.name}.")


# ── Shared helpers ─────────────────────────────────────────────────────────────

def _parse_acs_from_text(text: str) -> list:
    """Extract acceptance criteria from plain text (numbered, AC-prefixed or bulleted)."""
    numbered = re.findall(r'(?:^|\n)\s*(?:\d+[.)]\s*|AC\d*[:.]\s*)(.+)', text, re.MULTILINE)
    if numbered:
        return [ac.strip() for ac in numbered if ac.strip()]
    bulleted = re.findall(r'(?:^|\n)\s*[-*•]\s*(.+)', text, re.MULTILINE)
    if bulleted:
        return [ac.strip() for ac in bulleted if ac.strip()]
    return [l.strip() for l in text.split("\n") if l.strip()][:10]


def tracker_for(story_id: str) -> dict:
    trackers = config.trackers()
    if not trackers:
        raise RuntimeError("No trackers configured — add one to agent_config.json")
    for t in trackers:
        pattern = t.get("id_pattern")
        if pattern and re.match(pattern, story_id.strip()):
            return t
    return trackers[0]


def client_for(story_id: str) -> StoryClient:
    """Return a client for the tracker that owns this story ID."""
    return StoryClient(tracker_for(story_id))


def default_client() -> StoryClient:
    """Client for the first configured tracker (used for story discovery)."""
    trackers = config.trackers()
    if not trackers:
        raise RuntimeError("No trackers configured — add one to agent_config.json")
    return StoryClient(trackers[0])


if __name__ == "__main__":
    import sys

    if len(sys.argv) > 1:
        story_id = sys.argv[1]
        print(f"\nFetching story: {story_id}")
        story = client_for(story_id).get_story_details(story_id)
        print(f"  Name    : {story.get('Name')}")
        print(f"  Status  : {story.get('Status')}")
        print(f"  Desc    : {str(story.get('Description', ''))[:200]}")
        print(f"\n  Acceptance Criteria ({len(story['acceptance_criteria'])}):")
        for i, ac in enumerate(story["acceptance_criteria"], 1):
            print(f"    {i}. {ac[:100]}")
    else:
        print("Discovering testing stories without test coverage...")
        for s in default_client().find_stories_without_test_coverage():
            print(f"  {s['BusinessID']:12s}  [{s['Status']:15s}]  {s['Name'][:60]}")
