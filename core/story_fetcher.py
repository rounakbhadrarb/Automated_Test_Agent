#!/usr/bin/env python3
"""
story_fetcher.py — Story sources ("trackers") behind one common interface.

Each entry in the "trackers" list of agent_config.json has a "type":

  json            Local JSON file of stories — ideal for demos and offline runs.
  github_issues   GitHub Issues carrying a label (default "automated-test").
  jira            Jira Cloud / Data Center REST API v2.
  mcp             Any tracker exposed through an MCP server (tool names are configurable).

Every client offers the same methods:
  get_story_details(id)                 -> normalised story dict
  find_automated_test_stories()         -> [{BusinessID, Name, Status, TestCoverage}]
  find_stories_without_test_coverage()  -> same shape, coverage still empty
  post_comment(id, text)                -> add a note to the story
  record_test_coverage(id, result)      -> stage-10 write-back after tests are generated

client_for(story_id) picks the first enabled tracker whose id_pattern matches.
"""
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from core import config

def _get_token():
    """Token for MCP trackers: $TRACKER_TOKEN, else the Copilot CLI OAuth token."""
    token = os.environ.get("TRACKER_TOKEN")
    if token:
        return token
    from core.llm import _copilot_cli_token
    token = _copilot_cli_token()
    if not token:
        raise RuntimeError("No token found — set TRACKER_TOKEN or sign in to GitHub Copilot")
    return token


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


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _http_json(method: str, url: str, headers: dict, body=None, timeout=30):
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Accept": "application/json", "User-Agent": "automated-test-agent/1.0", **headers}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data, hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise RuntimeError(f"{method} {url} -> HTTP {e.code}: {e.read().decode()[:200]}") from e


def coverage_comment(story_id: str, result: dict) -> str:
    """Human-readable note posted back to the story after generation."""
    lines = [f"Automated Test Agent generated {result.get('scenarios', 0)} scenario(s) "
             f"for {story_id} in module '{result.get('module', '?')}' ({result.get('mode', '?')} mode)."]
    if result.get("feature_file"):
        lines.append(f"Feature file: {result['feature_file']}")
    if result.get("pr_url"):
        lines.append(f"Pull request: {result['pr_url']}")
    if result.get("verification"):
        lines.append(f"Verification run: {result['verification']}")
    if result.get("design_sources"):
        lines.append("Design sources: " + "; ".join(f"{d['doc']} › {d['section']}" for d in result["design_sources"]))
    lines.append(f"Run them with tag @{story_id}. Generated {_now()}.")
    return "\n".join(lines)


class BaseStoryClient:
    """Common behaviour shared by every tracker type."""

    def __init__(self, tracker: dict):
        self.tracker = tracker
        self.type = tracker.get("type", "mcp")
        self.name = tracker.get("name", self.type)

    def get_story_details(self, story_id: str) -> dict:
        raise NotImplementedError

    def find_automated_test_stories(self, status_filter=None) -> list:
        return []

    def find_stories_without_test_coverage(self) -> list:
        open_statuses = [s.lower() for s in self.tracker.get("open_statuses", [])]
        stories = self.find_automated_test_stories()
        return [s for s in stories
                if not str(s.get("TestCoverage", "")).strip()
                and (not open_statuses or str(s.get("Status", "")).lower() in open_statuses)]

    def post_comment(self, story_id: str, comment: str) -> dict:
        print(f"  [Story Update] {story_id}: {comment.splitlines()[0][:120]}")
        print(f"  ℹ️  {self.name} has no write-back configured — add the note manually.")
        return {"ok": False, "where": "console"}

    def record_test_coverage(self, story_id: str, result: dict) -> dict:
        """Stage 10 — tell the tracker that tests now exist for this story."""
        return self.post_comment(story_id, coverage_comment(story_id, result))


# ── Local JSON file ──────────────────────────────────────────────────────────

class JsonStoryClient(BaseStoryClient):
    """
    Stories kept in a JSON file: {"stories": [{id, title, description, status, category,
    priority, story_points, acceptance_criteria: [..], test_coverage, comments: [..]}]}.
    Write-back fills test_coverage and appends to comments.
    """

    def __init__(self, tracker: dict):
        super().__init__(tracker)
        self.path = config.repo_path(tracker["path"])

    def _load(self) -> dict:
        if not self.path.exists():
            raise RuntimeError(f"Story file not found: {self.path}")
        return json.loads(self.path.read_text())

    def _find(self, data: dict, story_id: str) -> dict | None:
        return next((s for s in data.get("stories", []) if s.get("id", "").lower() == story_id.lower()), None)

    def get_story_details(self, story_id: str) -> dict:
        s = self._find(self._load(), story_id)
        if not s:
            raise RuntimeError(f"Story {story_id} not found in {self.path}")
        acs = s.get("acceptance_criteria") or _parse_acs_from_text(s.get("description", ""))
        return {
            "BusinessID": s["id"],
            "Name": s.get("title", s["id"]),
            "Description": s.get("description", ""),
            "Status": s.get("status", ""),
            "Category": s.get("category", ""),
            "Priority": s.get("priority", ""),
            "StoryPoints": s.get("story_points"),
            "acceptance_criteria": acs,
            "URL": f"{self.path.name}#{s['id']}",
            "_raw": s,
        }

    def find_automated_test_stories(self, status_filter=None) -> list:
        category = self.tracker.get("category")
        rows = [s for s in self._load().get("stories", [])
                if not category or s.get("category", "").lower() == category.lower()]
        return [{"BusinessID": s.get("id", "?"), "Name": s.get("title", "?"),
                 "Status": s.get("status", "?"), "TestCoverage": s.get("test_coverage", "") or ""}
                for s in rows]

    def _update(self, story_id: str, mutate) -> dict:
        data = self._load()
        s = self._find(data, story_id)
        if not s:
            return {"ok": False, "where": str(self.path)}
        mutate(s)
        self.path.write_text(json.dumps(data, indent=2) + "\n")
        return {"ok": True, "where": str(self.path)}

    def post_comment(self, story_id: str, comment: str) -> dict:
        return self._update(story_id, lambda s: s.setdefault("comments", []).append(
            {"author": "automated-test-agent", "date": _now(), "text": comment}))

    def record_test_coverage(self, story_id: str, result: dict) -> dict:
        comment = coverage_comment(story_id, result)

        def mutate(s):
            s["test_coverage"] = result.get("pr_url") or result.get("feature_file") or "generated"
            if self.tracker.get("done_status"):
                s["status"] = self.tracker["done_status"]
            s.setdefault("comments", []).append({"author": "automated-test-agent", "date": _now(), "text": comment})
        return self._update(story_id, mutate)


# ── GitHub Issues ────────────────────────────────────────────────────────────

class GitHubIssuesClient(BaseStoryClient):
    """
    Issues labelled "automated-test" are testing stories. Story IDs: GH-12 (or #12).
    Acceptance criteria come from the list under an "Acceptance Criteria" heading in the body.
    Write-back adds a comment and the "tests-generated" label (that label = coverage exists).
    """
    API = "https://api.github.com"

    def __init__(self, tracker: dict):
        super().__init__(tracker)
        self.repo = tracker.get("repo") or config.github_repo()
        self.label = tracker.get("label", "automated-test")
        self.coverage_label = tracker.get("coverage_label", "tests-generated")
        self.prefix = tracker.get("id_prefix", "GH-")

    def _headers(self) -> dict:
        token = os.environ.get(self.tracker.get("token_env", ""), "") if self.tracker.get("token_env") else ""
        token = token or config.github_token()
        h = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            h["Authorization"] = f"Bearer {token}"
        return h

    def _number(self, story_id: str) -> int:
        m = re.search(r"(\d+)$", story_id.strip())
        if not m:
            raise ValueError(f"Not a GitHub issue id: {story_id}")
        return int(m.group(1))

    def _story_id(self, number: int) -> str:
        return f"{self.prefix}{number}"

    def get_story_details(self, story_id: str) -> dict:
        n = self._number(story_id)
        issue = _http_json("GET", f"{self.API}/repos/{self.repo}/issues/{n}", self._headers())
        if not issue:
            raise RuntimeError(f"Issue #{n} not found in {self.repo}")
        body = issue.get("body") or ""
        labels = [l["name"] for l in issue.get("labels", [])]
        return {
            "BusinessID": self._story_id(n),
            "Name": issue.get("title", ""),
            "Description": _strip_html(body),
            "Status": issue.get("state", ""),
            "Category": ", ".join(labels),
            "Priority": "",
            "StoryPoints": None,
            "acceptance_criteria": _parse_acs_from_text(body),
            "URL": issue.get("html_url", ""),
            "_raw": issue,
        }

    def find_automated_test_stories(self, status_filter=None) -> list:
        q = urllib.parse.urlencode({"labels": self.label, "state": "all", "per_page": 100})
        rows = _http_json("GET", f"{self.API}/repos/{self.repo}/issues?{q}", self._headers()) or []
        out = []
        for i in rows:
            if "pull_request" in i:
                continue
            labels = [l["name"] for l in i.get("labels", [])]
            out.append({"BusinessID": self._story_id(i["number"]), "Name": i["title"],
                        "Status": i["state"], "TestCoverage": self.coverage_label if self.coverage_label in labels else ""})
        return out

    def find_stories_without_test_coverage(self) -> list:
        return [s for s in self.find_automated_test_stories() if s["Status"] == "open" and not s["TestCoverage"]]

    def post_comment(self, story_id: str, comment: str) -> dict:
        n = self._number(story_id)
        _http_json("POST", f"{self.API}/repos/{self.repo}/issues/{n}/comments", self._headers(), {"body": comment})
        return {"ok": True, "where": f"{self.repo}#{n}"}

    def record_test_coverage(self, story_id: str, result: dict) -> dict:
        res = self.post_comment(story_id, coverage_comment(story_id, result))
        _http_json("POST", f"{self.API}/repos/{self.repo}/issues/{self._number(story_id)}/labels",
                   self._headers(), {"labels": [self.coverage_label]})
        return res


# ── Jira ─────────────────────────────────────────────────────────────────────

class JiraClient(BaseStoryClient):
    """
    Jira REST API v2. Config keys:
      base_url            https://your-site.atlassian.net
      email_env           env var holding the account e-mail (Cloud, basic auth) — default JIRA_EMAIL
      token_env           env var holding the API token / PAT — default JIRA_API_TOKEN
      jql                 discovery query (default: labels = automated-test)
      search_path         /rest/api/2/search/jql (Cloud) or /rest/api/2/search (Data Center)
      fields.acceptance_criteria   custom field id holding ACs (optional; else parsed from description)
      coverage_label      label added on write-back and used to detect coverage
    With no e-mail configured the token is sent as a Bearer PAT (Data Center).
    """

    def __init__(self, tracker: dict):
        super().__init__(tracker)
        self.base = tracker["base_url"].rstrip("/")
        self.fields = tracker.get("fields", {})
        self.coverage_label = tracker.get("coverage_label", "tests-generated")

    def _headers(self) -> dict:
        token = os.environ.get(self.tracker.get("token_env", "JIRA_API_TOKEN"), "")
        email = os.environ.get(self.tracker.get("email_env", "JIRA_EMAIL"), "")
        if not token:
            raise RuntimeError(f"Set ${self.tracker.get('token_env', 'JIRA_API_TOKEN')} for {self.name}")
        if email:
            return {"Authorization": "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()}
        return {"Authorization": f"Bearer {token}"}

    def _field_list(self) -> str:
        names = ["summary", "description", "status", "priority", "labels", "issuetype"]
        names += [v for v in (self.fields.get("acceptance_criteria"), self.fields.get("story_points")) if v]
        return ",".join(names)

    @staticmethod
    def _text(value) -> str:
        if isinstance(value, dict):  # Atlassian document format (rich text)
            parts = []

            def walk(node):
                if node.get("type") == "text":
                    parts.append(node.get("text", ""))
                for child in node.get("content", []) or []:
                    walk(child)
                if node.get("type") in ("paragraph", "listItem", "heading"):
                    parts.append("\n")
            walk(value)
            return "".join(parts)
        return value or ""

    def get_story_details(self, story_id: str) -> dict:
        key = story_id.strip().upper()
        issue = _http_json("GET", f"{self.base}/rest/api/2/issue/{key}?fields={self._field_list()}", self._headers())
        if not issue:
            raise RuntimeError(f"Jira issue {key} not found")
        f = issue.get("fields", {})
        desc = self._text(f.get("description"))
        ac_field = self.fields.get("acceptance_criteria")
        acs = _parse_acs_from_text(self._text(f.get(ac_field))) if ac_field and f.get(ac_field) else _parse_acs_from_text(desc)
        return {
            "BusinessID": key,
            "Name": f.get("summary", key),
            "Description": _strip_html(desc),
            "Status": (f.get("status") or {}).get("name", ""),
            "Category": ", ".join(f.get("labels", [])),
            "Priority": (f.get("priority") or {}).get("name", ""),
            "StoryPoints": f.get(self.fields.get("story_points", ""), None),
            "acceptance_criteria": acs,
            "URL": f"{self.base}/browse/{key}",
            "_raw": issue,
        }

    def find_automated_test_stories(self, status_filter=None) -> list:
        jql = self.tracker.get("jql", 'labels = "automated-test" ORDER BY created DESC')
        q = urllib.parse.urlencode({"jql": jql, "fields": "summary,status,labels", "maxResults": 50})
        path = self.tracker.get("search_path", "/rest/api/2/search/jql")
        res = _http_json("GET", f"{self.base}{path}?{q}", self._headers()) or {}
        out = []
        for i in res.get("issues", []):
            f = i.get("fields", {})
            out.append({"BusinessID": i["key"], "Name": f.get("summary", ""),
                        "Status": (f.get("status") or {}).get("name", ""),
                        "TestCoverage": self.coverage_label if self.coverage_label in f.get("labels", []) else ""})
        return out

    def post_comment(self, story_id: str, comment: str) -> dict:
        key = story_id.strip().upper()
        _http_json("POST", f"{self.base}/rest/api/2/issue/{key}/comment", self._headers(), {"body": comment})
        return {"ok": True, "where": f"{self.base}/browse/{key}"}

    def record_test_coverage(self, story_id: str, result: dict) -> dict:
        res = self.post_comment(story_id, coverage_comment(story_id, result))
        _http_json("PUT", f"{self.base}/rest/api/2/issue/{story_id.strip().upper()}", self._headers(),
                   {"update": {"labels": [{"add": self.coverage_label}]}})
        return res


# ── MCP ──────────────────────────────────────────────────────────────────────

class McpStoryClient(BaseStoryClient):
    """Tracker exposed through an MCP server (streamable HTTP). One session per instance."""

    def __init__(self, tracker: dict):
        super().__init__(tracker)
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
            "URL": s.get(f.get("url", "URL"), ""),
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

    def post_comment(self, story_id: str, comment: str) -> dict:
        """Write-back through the tracker's "write_back" tool, if one is configured."""
        spec = self.tracker.get("write_back")
        if not spec:
            return super().post_comment(story_id, comment)
        args = {k: (v.replace("{story_id}", story_id).replace("{comment}", comment) if isinstance(v, str) else v)
                for k, v in spec.get("arguments", {}).items()}
        self._call_tool(spec["tool"], args, req_id=20)
        return {"ok": True, "where": f"{self.name} ({spec['tool']})"}

# ── Shared helpers ─────────────────────────────────────────────────────────────

AC_HEADING = re.compile(r"^\s*(?:#+|h\d\.|\*\*)?\s*acceptance criteria\s*:?\**\s*$", re.IGNORECASE | re.MULTILINE)


def _parse_acs_from_text(text: str) -> list:
    """
    Extract acceptance criteria from plain text / Markdown / Jira wiki markup.
    If an "Acceptance Criteria" heading exists, only the list below it is used.
    """
    text = text or ""
    m = AC_HEADING.search(text)
    if m:
        section = text[m.end():]
        nxt = re.search(r"^\s*(?:#{1,6}\s|h\d\.\s)", section, re.MULTILINE)
        text = section[:nxt.start()] if nxt else section
    numbered = re.findall(r'(?:^|\n)\s*(?:\d+[.)]\s*|AC\d*[:.]\s*|#\s+)(.+)', text, re.MULTILINE)
    if numbered:
        return [ac.strip() for ac in numbered if ac.strip()]
    bulleted = re.findall(r'(?:^|\n)\s*[-*•]\s*(?:\[[ xX]\]\s*)?(.+)', text, re.MULTILINE)
    if bulleted:
        return [ac.strip() for ac in bulleted if ac.strip()]
    return [l.strip() for l in text.split("\n") if l.strip()][:10]


CLIENT_TYPES = {
    "json": JsonStoryClient,
    "github_issues": GitHubIssuesClient,
    "jira": JiraClient,
    "mcp": McpStoryClient,
}

# Backwards-compatible name
StoryClient = McpStoryClient


def make_client(tracker: dict) -> BaseStoryClient:
    kind = tracker.get("type", "mcp")
    if kind not in CLIENT_TYPES:
        raise ValueError(f"Unknown tracker type '{kind}'. Choose one of: {', '.join(CLIENT_TYPES)}")
    return CLIENT_TYPES[kind](tracker)


def tracker_for(story_id: str) -> dict:
    trackers = config.trackers()
    if not trackers:
        raise RuntimeError("No trackers configured — add one to agent_config.json")
    for t in trackers:
        pattern = t.get("id_pattern")
        if pattern and re.match(pattern, story_id.strip(), re.IGNORECASE):
            return t
    return trackers[0]


def client_for(story_id: str) -> BaseStoryClient:
    """Return a client for the tracker that owns this story ID."""
    return make_client(tracker_for(story_id))


def default_client() -> BaseStoryClient:
    """Client for the first enabled tracker."""
    trackers = config.trackers()
    if not trackers:
        raise RuntimeError("No trackers configured — add one to agent_config.json")
    return make_client(trackers[0])


def all_clients() -> list:
    """One client per enabled tracker (used for --list / --auto discovery)."""
    return [make_client(t) for t in config.trackers()]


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
        for client in all_clients():
            print(f"  [{client.name}]")
            for s in client.find_stories_without_test_coverage():
                print(f"    {s['BusinessID']:12s}  [{s['Status']:15s}]  {s['Name'][:60]}")
