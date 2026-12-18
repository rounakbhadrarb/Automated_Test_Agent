#!/usr/bin/env python3
"""
Evaluation harness for the design-document RAG stage (DESIGN.md § B9).

  python3 eval/run_eval.py --retrieval-only                      # retrieval ablation only (cheap)
  python3 eval/run_eval.py --configs skill_only,skill_rag --runs 3
  python3 eval/run_eval.py --stories STORY-105,GH-1 --runs 1     # subset
  python3 eval/run_eval.py --report eval/results/<timestamp>     # rebuild report.md from runs.jsonl

Retrieval metrics (P@k, R@k, MRR) are computed against the hand-labelled sections in
eval/dataset.json for BM25-only, dense-only, hybrid and hybrid without the module filter.

Generation runs call agent.py once per (story, config, run) in a git worktree of the target
repository that is reset to the same base commit before every run, with
--no-pr --no-story-update --verify. Nothing is pushed and the main checkout is never touched.
"""
import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

AGENT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(AGENT_ROOT))

from core import config, llm  # noqa: E402
from core.rag import embeddings  # noqa: E402
from core.rag.index import load_index  # noqa: E402
from core.rag.retriever import retrieve, story_queries  # noqa: E402
from core.story_fetcher import client_for  # noqa: E402

DATASET = AGENT_ROOT / "eval" / "dataset.json"
RESULTS = AGENT_ROOT / "eval" / "results"
CONFIGS = {"skill_only": ["--no-rag"], "skill_rag": []}
RETRIEVAL_MODES = [("bm25", "bm25", True), ("dense", "dense", True),
                   ("hybrid", "hybrid", True), ("hybrid_no_filter", "hybrid", False)]
CUTOFFS = (3, 6)


# ── helpers ─────────────────────────────────────────────────────────────────
def load_dataset(only: list = None) -> list:
    stories = json.loads(DATASET.read_text())["stories"]
    return [s for s in stories if not only or s["id"] in only]


def fetch(story_id: str) -> dict:
    s = client_for(story_id).get_story_details(story_id)
    return {"title": s.get("Name", ""), "description": s.get("Description", ""),
            "acs": s.get("acceptance_criteria", [])}


def section_of(chunk_id: str) -> str:
    return chunk_id.rsplit("#", 1)[0]


def mean(xs):
    xs = [x for x in xs if x is not None]
    return round(sum(xs) / len(xs), 3) if xs else None


def git(*args, cwd) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


# ── retrieval ───────────────────────────────────────────────────────────────
def retrieval_metrics(ranked_sections: list, gold: set, k: int) -> dict:
    top = ranked_sections[:k]
    hits = [s in gold for s in top]
    first = next((n for n, s in enumerate(ranked_sections, start=1) if s in gold), None)
    return {"p": round(sum(hits) / k, 3), "r": round(len(gold & set(top)) / len(gold), 3),
            "rr": round(1 / first, 3) if first else 0.0}


def run_retrieval(stories: list, out: Path) -> dict:
    idx = load_index()
    for w in idx.warnings:
        print(f"  ⚠ {w}")
    top_k = max(CUTOFFS)
    rows = []
    for st in stories:
        story = fetch(st["id"])
        queries = story_queries(story["title"], story["description"], story["acs"])
        qv = embeddings.embed(queries) if idx.has_vectors() else None
        gold = set(st["gold"])
        for name, mode, use_filter in RETRIEVAL_MODES:
            if mode != "bm25" and qv is None:
                continue
            passages, used = retrieve(idx, queries, st["module"] if use_filter else None, mode,
                                      top_k=top_k, query_vectors=qv)
            ranked = [section_of(p.chunk.id) for p in sorted(passages, key=lambda p: -p.score)]
            row = {"story": st["id"], "mode": name, "used": used, "new_facts": st["new_facts_only_in_docs"],
                   "retrieved": ranked, "gold": sorted(gold)}
            for k in CUTOFFS:
                m = retrieval_metrics(ranked, gold, k)
                row[f"P@{k}"], row[f"R@{k}"] = m["p"], m["r"]
            row["MRR"] = retrieval_metrics(ranked, gold, top_k)["rr"]
            rows.append(row)
        print(f"  {st['id']:<10} " + "  ".join(
            f"{r['mode']}: R@6={r['R@6']:.2f}" for r in rows if r["story"] == st["id"]))

    with (out / "retrieval.jsonl").open("w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")
    summary = {}
    for name, *_ in RETRIEVAL_MODES:
        rs = [r for r in rows if r["mode"] == name]
        if rs:
            summary[name] = {m: mean(r[m] for r in rs) for m in
                             [f"P@{k}" for k in CUTOFFS] + [f"R@{k}" for k in CUTOFFS] + ["MRR"]}
            summary[name]["stories"] = len(rs)
    (out / "retrieval_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


# ── generation ──────────────────────────────────────────────────────────────
class Worktree:
    """One detached worktree of the target repo, reset to `base` before every run."""

    def __init__(self, repo: Path, path: Path):
        self.repo, self.path = repo, path
        self.base = git("rev-parse", "HEAD", cwd=repo)

    def reset(self):
        if not (self.path / ".git").exists():
            self.path.parent.mkdir(parents=True, exist_ok=True)
            git("worktree", "prune", cwd=self.repo)
            git("worktree", "add", "--detach", "-f", str(self.path), self.base, cwd=self.repo)
        git("checkout", "-q", "--detach", "-f", self.base, cwd=self.path)
        git("reset", "-q", "--hard", self.base, cwd=self.path)
        git("clean", "-fdq", cwd=self.path)      # keeps ignored build/ outputs for faster Gradle runs


JUDGE_PROMPT = """You grade whether generated Cucumber scenarios cover a user story's acceptance criteria.

An acceptance criterion is COVERED when at least one scenario performs the action it describes AND
checks its expected outcome (the status code and, when the criterion names one, the key value or the
message). A scenario that only performs the call without checking the outcome does not cover it.

ACCEPTANCE CRITERIA
{acs}

GENERATED SCENARIOS
{gherkin}

Answer with JSON only: {{"covered": [<numbers of covered criteria>], "notes": "<one short sentence>"}}"""


def judge_coverage(acs: list, gherkin: str) -> dict:
    if not acs or not gherkin.strip():
        return {"ac_total": len(acs), "ac_covered": 0 if acs else None, "judge_notes": "no scenarios"}
    prompt = JUDGE_PROMPT.format(acs="\n".join(f"{n}. {a}" for n, a in enumerate(acs, start=1)),
                                 gherkin=gherkin[:12000])
    try:
        raw = llm.chat(prompt, system="You are a strict QA reviewer. Reply with JSON only.", max_tokens=300)
        data = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
        covered = sorted({int(n) for n in data.get("covered", []) if 1 <= int(n) <= len(acs)})
        return {"ac_total": len(acs), "ac_covered": len(covered), "ac_covered_ids": covered,
                "judge_notes": str(data.get("notes", ""))[:200]}
    except Exception as e:
        return {"ac_total": len(acs), "ac_covered": None, "judge_notes": f"judge failed: {str(e)[:120]}"}


def run_one(wt: Worktree, story_id: str, cfg: str, run: int, logs: Path, timeout: int) -> dict:
    wt.reset()
    tag = f"{story_id}-{cfg}-r{run}"
    json_out = logs / f"{tag}.json"
    cmd = [sys.executable, str(AGENT_ROOT / "agent.py"), "--story", story_id,
           "--no-pr", "--no-story-update", "--verify", "--json-out", str(json_out), *CONFIGS[cfg]]
    env = {**os.environ, "AGENT_REPO_ROOT": str(wt.path), "PYTHONUNBUFFERED": "1"}
    started = time.time()
    try:
        proc = subprocess.run(cmd, cwd=AGENT_ROOT, env=env, capture_output=True, text=True, timeout=timeout)
        (logs / f"{tag}.log").write_text(proc.stdout + "\n--- stderr ---\n" + proc.stderr)
    except subprocess.TimeoutExpired:
        (logs / f"{tag}.log").write_text("timed out")
    res = json.loads(json_out.read_text()) if json_out.exists() else {"ok": False, "error": "no result file"}
    return {"story": story_id, "config": cfg, "run": run, "wall_seconds": round(time.time() - started, 1),
            "result": res}


def flatten(rec: dict, acs: list, judge: bool) -> dict:
    res, m = rec["result"], rec["result"].get("metrics", {}) or {}
    ver = res.get("verification") or {}
    passed, failed = len(ver.get("passed", []) or []), len(ver.get("failed", []) or [])
    validated = bool(m.get("validation_ok"))
    compiled = None
    if validated and ver:
        compiled = bool(ver.get("ran")) and "compile" not in str(ver.get("error", "")).lower()
    reuse = m.get("reuse") or {}
    cit = m.get("citations") or {}
    usage = m.get("llm") or {}
    rag = res.get("rag") or {}
    row = {
        "story": rec["story"], "config": rec["config"], "run": rec["run"],
        "ok": bool(res.get("ok")), "error": res.get("error", ""), "module": res.get("module", ""),
        "scenarios": res.get("scenarios", 0) or 0, "passed": passed, "failed": failed,
        "validated": validated, "first_pass_ok": m.get("first_pass_ok"), "repaired": m.get("repaired"),
        "uncovered_before_repair": m.get("uncovered_before_repair"), "compiled": compiled,
        "steps": reuse.get("steps"), "reused_steps": reuse.get("reused"), "reuse_ratio": reuse.get("ratio"),
        "citations": cit.get("citations"), "valid_citations": cit.get("valid"),
        "rag_mode": rag.get("mode", ""), "rag_passages": len(rag.get("passages", []) or []),
        "llm_calls": usage.get("calls"), "prompt_tokens": usage.get("prompt_tokens"),
        "completion_tokens": usage.get("completion_tokens"), "agent_seconds": m.get("seconds"),
        "wall_seconds": rec["wall_seconds"],
    }
    if judge:
        row.update(judge_coverage(acs, res.get("gherkin", "")))
    return row


def summarise(rows: list) -> dict:
    out = {}
    for cfg in dict.fromkeys(r["config"] for r in rows):
        rs = [r for r in rows if r["config"] == cfg]
        n = len(rs)
        scen = sum(r["scenarios"] for r in rs)
        passed = sum(r["passed"] for r in rs)
        comp = [r for r in rs if r["compiled"] is not None]
        cits = sum(r["citations"] or 0 for r in rs)
        steps = sum(r["steps"] or 0 for r in rs)
        acs = [r for r in rs if r.get("ac_covered") is not None]
        out[cfg] = {
            "runs": n,
            "scenarios": scen, "passed": passed,
            "scenario_pass_rate": round(passed / scen, 3) if scen else None,
            "runs_validated": sum(r["validated"] for r in rs),
            "compile_success": f"{sum(r['compiled'] for r in comp)}/{len(comp)}",
            "first_pass_validation": round(sum(bool(r["first_pass_ok"]) for r in rs) / n, 3),
            "hallucinated_steps_mean": mean(r["uncovered_before_repair"] for r in rs),
            "step_reuse_ratio": round(sum(r["reused_steps"] or 0 for r in rs) / steps, 3) if steps else None,
            "ac_coverage": round(sum(r["ac_covered"] for r in acs) / sum(r["ac_total"] for r in acs), 3)
            if acs and sum(r["ac_total"] for r in acs) else None,
            "citation_validity": round(sum(r["valid_citations"] or 0 for r in rs) / cits, 3) if cits else None,
            "citations_per_run": round(cits / n, 2),
            "prompt_tokens_mean": mean(r["prompt_tokens"] for r in rs),
            "seconds_mean": mean(r["agent_seconds"] for r in rs),
        }
    return out


def per_story(rows: list) -> list:
    table = {}
    for r in rows:
        t = table.setdefault(r["story"], {})
        c = t.setdefault(r["config"], [0, 0, 0, 0])
        c[0] += r["passed"]; c[1] += r["scenarios"]
        c[2] += r.get("ac_covered") or 0; c[3] += r.get("ac_total") or 0
    return [(s, t) for s, t in table.items()]


# ── report ──────────────────────────────────────────────────────────────────
def write_report(out: Path):
    meta = json.loads((out / "meta.json").read_text()) if (out / "meta.json").exists() else {}
    lines = [f"# RAG evaluation — {out.name}", ""]
    if meta:
        lines += [f"* Target repo: `{meta.get('repo')}` @ `{meta.get('base', '')[:10]}`",
                  f"* LLM: {meta.get('llm')} · embeddings: {meta.get('embeddings')}",
                  f"* Index: {meta.get('index')}", f"* Stories: {', '.join(meta.get('stories', []))}", ""]

    rpath = out / "retrieval_summary.json"
    if rpath.exists():
        rs = json.loads(rpath.read_text())
        cols = [f"P@{k}" for k in CUTOFFS] + [f"R@{k}" for k in CUTOFFS] + ["MRR"]
        lines += ["## Retrieval (hand-labelled gold sections)", "",
                  "| Mode | " + " | ".join(cols) + " |", "|---" * (len(cols) + 1) + "|"]
        for mode, v in rs.items():
            lines.append(f"| {mode} | " + " | ".join(f"{v[c]:.3f}" for c in cols) + " |")
        lines.append("")
        rows = [json.loads(l) for l in (out / "retrieval.jsonl").read_text().splitlines()]
        hy = [r for r in rows if r["mode"] == "hybrid"]
        lines += ["Hybrid, per story:", "", "| Story | P@6 | R@6 | MRR | Missed gold sections |", "|---|---|---|---|---|"]
        for r in hy:
            missed = [g.split("docs/design/", 1)[-1] for g in r["gold"] if g not in r["retrieved"]]
            lines.append(f"| {r['story']} | {r['P@6']:.2f} | {r['R@6']:.2f} | {r['MRR']:.2f} | "
                         f"{', '.join(missed) or '—'} |")
        lines.append("")

    gpath = out / "runs.jsonl"
    if gpath.exists():
        rows = [json.loads(l) for l in gpath.read_text().splitlines() if l.strip()]
        summ = summarise(rows)
        (out / "summary.json").write_text(json.dumps(summ, indent=2) + "\n")
        keys = list(next(iter(summ.values())).keys()) if summ else []
        with (out / "summary.csv").open("w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["config", *keys])
            for cfg, v in summ.items():
                w.writerow([cfg, *[v[k] for k in keys]])
        lines += ["## Generation: skill-only vs skill + RAG", "",
                  "| Metric | " + " | ".join(summ) + " |", "|---" * (len(summ) + 1) + "|"]
        for k in keys:
            lines.append(f"| {k} | " + " | ".join(str(summ[c][k]) for c in summ) + " |")
        cfgs = list(summ)
        lines += ["", "Per story (scenarios passed / generated · ACs covered / total):", "",
                  "| Story | " + " | ".join(cfgs) + " |", "|---" * (len(cfgs) + 1) + "|"]
        for story, t in per_story(rows):
            cells = []
            for c in cfgs:
                p, s, a, at = t.get(c, [0, 0, 0, 0])
                cells.append(f"{p}/{s} · {a}/{at}" if at else f"{p}/{s}")
            lines.append(f"| {story} | " + " | ".join(cells) + " |")
        errs = [r for r in rows if r["error"]]
        if errs:
            lines += ["", "Runs that stopped early:", ""]
            lines += [f"* {r['story']} / {r['config']} / run {r['run']}: {r['error']}" for r in errs]
        lines.append("")
    (out / "report.md").write_text("\n".join(lines) + "\n")
    print(f"\n📄 {out / 'report.md'}")


# ── main ────────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description="Evaluate the RAG stage (retrieval + generation A/B)")
    ap.add_argument("--configs", default="skill_only,skill_rag", help=f"comma list of {list(CONFIGS)}")
    ap.add_argument("--runs", type=int, default=1, help="runs per story and config")
    ap.add_argument("--start-run", type=int, default=1,
                    help="index of the first run (to add more runs to an earlier evaluation)")
    ap.add_argument("--pause", type=float, default=0, help="seconds to wait between agent runs "
                    "(helps stay under provider rate limits)")
    ap.add_argument("--stories", help="comma list of story ids (default: all in dataset.json)")
    ap.add_argument("--retrieval-only", action="store_true")
    ap.add_argument("--skip-retrieval", action="store_true")
    ap.add_argument("--no-judge", action="store_true", help="skip the LLM AC-coverage judge")
    ap.add_argument("--worktree", default=str(Path.home() / ".cache" / "ata-eval" / "worktree"),
                    help="path of the evaluation worktree")
    ap.add_argument("--timeout", type=int, default=1800, help="seconds per agent run")
    ap.add_argument("--report", metavar="DIR", help="only rebuild report.md for an existing results dir")
    a = ap.parse_args()

    if a.report:
        write_report(Path(a.report))
        return

    stories = load_dataset(a.stories.split(",") if a.stories else None)
    if not stories:
        sys.exit("No matching stories in eval/dataset.json")
    out = RESULTS / datetime.now().strftime("%Y%m%d-%H%M%S")
    (out / "logs").mkdir(parents=True)
    repo = config.repo_root()
    idx = load_index()
    meta = {"repo": str(repo), "base": git("rev-parse", "HEAD", cwd=repo), "llm": llm.describe(),
            "embeddings": embeddings.model_id(),
            "index": f"{len(idx.chunks)} chunks from {len(idx.files)} documents",
            "stories": [s["id"] for s in stories], "configs": a.configs, "runs": a.runs,
            "rag": config.rag()["retrieval"]}
    (out / "meta.json").write_text(json.dumps(meta, indent=2) + "\n")

    if not a.skip_retrieval:
        print("🔎 Retrieval ablation")
        for mode, v in run_retrieval(stories, out).items():
            print(f"  {mode:<17} " + "  ".join(f"{k}={v[k]}" for k in v if k != "stories"))

    if not a.retrieval_only:
        cfgs = [c.strip() for c in a.configs.split(",") if c.strip()]
        bad = [c for c in cfgs if c not in CONFIGS]
        if bad:
            sys.exit(f"Unknown config(s): {bad}")
        wt = Worktree(repo, Path(a.worktree))
        acs = {s["id"]: fetch(s["id"])["acs"] for s in stories}
        total, n = len(stories) * len(cfgs) * a.runs, 0
        print(f"\n🧪 Generation: {total} runs in {wt.path} (base {wt.base[:10]})")
        with (out / "runs.jsonl").open("a") as f:
            for run in range(a.start_run, a.start_run + a.runs):
                for st in stories:
                    for cfg in cfgs:              # alternate configs so drift in the API/LLM affects both
                        if n and a.pause:
                            time.sleep(a.pause)
                        n += 1
                        rec = run_one(wt, st["id"], cfg, run, out / "logs", a.timeout)
                        row = flatten(rec, acs[st["id"]], judge=not a.no_judge)
                        f.write(json.dumps(row) + "\n"); f.flush()
                        cov = f" · AC {row.get('ac_covered')}/{row.get('ac_total')}" if not a.no_judge else ""
                        print(f"  [{n}/{total}] {st['id']:<10} {cfg:<10} r{run}: "
                              f"{row['passed']}/{row['scenarios']} passed{cov}"
                              f"{' · ' + row['error'] if row['error'] else ''} ({row['wall_seconds']}s)")
        wt.reset()
    write_report(out)


if __name__ == "__main__":
    main()
