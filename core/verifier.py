#!/usr/bin/env python3
"""
verifier.py — Optional post-write check (agent.py --verify).

Runs the generated scenarios for one story with the command from the "verify"
section of agent_config.json and summarises the JUnit XML results, e.g.

  "verify": {
    "command": "./gradlew test -Dtags=@{story_id} --console=plain -q",
    "results_glob": "build/test-results/test/*.xml",
    "timeout": 900
  }
"""
import shlex
import subprocess
import time
import xml.etree.ElementTree as ET

from core import config


def verify_story(story_id: str) -> dict:
    spec = config.load().get("verify")
    if not spec or not spec.get("command"):
        return {"ok": False, "ran": False, "error": "No verify.command configured"}

    workdir = config.test_module_root()
    command = spec["command"].replace("{story_id}", story_id)
    started = time.time()
    try:
        proc = subprocess.run(shlex.split(command), cwd=workdir, capture_output=True, text=True,
                              timeout=spec.get("timeout", 900))
    except subprocess.TimeoutExpired:
        return {"ok": False, "ran": True, "error": f"Timed out: {command}"}

    passed, failed = [], []
    for xml in workdir.glob(spec.get("results_glob", "build/test-results/test/*.xml")):
        if xml.stat().st_mtime < started - 1:
            continue  # result file from an earlier run
        for case in ET.parse(xml).getroot().iter("testcase"):
            if case.find("skipped") is not None:
                continue
            problem = case.find("failure") if case.find("failure") is not None else case.find("error")
            name = case.get("name", "?").strip()
            if problem is None:
                passed.append(name)
            else:
                msg = (problem.get("message") or problem.text or "").strip().splitlines()
                failed.append({"name": name, "message": msg[0][:200] if msg else ""})

    total = len(passed) + len(failed)
    if total == 0:
        tail = (proc.stdout + proc.stderr).strip().splitlines()[-15:]
        return {"ok": False, "ran": True, "error": "No test results — build or compile error?",
                "output": "\n".join(tail)}
    return {"ok": not failed, "ran": True, "passed": passed, "failed": failed,
            "summary": f"{len(passed)}/{total} scenarios passed"}


def print_verification(result: dict):
    if result.get("error"):
        print(f"  ⚠ {result['error']}")
        if result.get("output"):
            print("    " + result["output"].replace("\n", "\n    "))
        return
    print(f"  {'✅' if result['ok'] else '⚠'} {result['summary']}")
    for f in result["failed"]:
        print(f"    ✗ {f['name']}\n      {f['message']}")


if __name__ == "__main__":
    import sys
    print_verification(verify_story(sys.argv[1]))
