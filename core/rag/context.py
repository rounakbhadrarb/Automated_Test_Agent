#!/usr/bin/env python3
"""
context.py — Turns retrieved passages into the prompt block and handles citations.

  * prompt_block      — "## DESIGN CONTEXT" text inserted into the scenario and Java prompts
  * apply_citations   — reads "# Sources: D1, D3" comments written by the model, reports unknown
                        labels and rewrites them into stable "# Source: <doc> › <section>" lines
  * source lists      — for the PR body (GitHub links to exact lines) and the story comment
"""
import re
from dataclasses import dataclass, field

SOURCES_LINE = re.compile(r"^(\s*)#\s*Sources?\s*:\s*(.+?)\s*$", re.IGNORECASE)
LABEL = re.compile(r"\bD(\d+)\b")

RULES = """Rules for the DESIGN CONTEXT:
- Endpoints, request fields, response fields, status codes and messages must come from the story,
  its acceptance criteria or the DESIGN CONTEXT. When the DESIGN CONTEXT and the skill file disagree
  on such a fact, the DESIGN CONTEXT wins; the skill file still decides code style, helpers and step wording.
- If a fact you need is in none of these sources, do not invent it — write a narrower scenario instead."""

GHERKIN_RULE = ("- Directly above each scenario that relies on a design fact, add a comment line "
                "`# Sources: D1, D3` listing the passages used (only labels shown above).")


@dataclass
class DesignContext:
    passages: list = field(default_factory=list)
    mode: str = "off"                 # hybrid | bm25 | dense | off
    warnings: list = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    cited: list = field(default_factory=list)       # labels actually cited by the model

    @property
    def labels(self) -> dict:
        return {p.label: p for p in self.passages}

    @property
    def prompt_block(self) -> str:
        if not self.passages:
            return ""
        parts = ["## DESIGN CONTEXT (retrieved from the project's design documents)"]
        for p in self.passages:
            c = p.chunk
            parts.append(f"[{p.label}] {c.doc} › {_short_section(c.section)} (lines {c.lines[0]}–{c.lines[1]})\n{c.text}")
        return "\n\n".join(parts) + "\n\n" + RULES

    def gherkin_block(self) -> str:
        return f"{self.prompt_block}\n{GHERKIN_RULE}" if self.passages else ""

    # ── citations ────────────────────────────────────────────────
    def apply_citations(self, gherkin: str) -> tuple:
        """Return (rewritten gherkin, warnings). Unknown labels are dropped and reported."""
        known, warnings, out = self.labels, [], []
        for line in gherkin.split("\n"):
            m = SOURCES_LINE.match(line)
            if not m:
                out.append(line)
                continue
            indent, refs = m.group(1), m.group(2)
            labels = [f"D{n}" for n in LABEL.findall(refs)]
            if not labels:                         # already a stable "# Source: doc › section" line
                out.append(line)
                continue
            for lab in labels:
                if lab not in known:
                    warnings.append(f"Unknown design citation {lab} removed")
                elif lab not in self.cited:
                    self.cited.append(lab)
            seen = []
            for lab in labels:
                if lab in known:
                    ref = f"{known[lab].chunk.doc} › {_short_section(known[lab].chunk.section)}"
                    if ref not in seen:
                        seen.append(ref)
            out += [f"{indent}# Source: {ref}" for ref in seen]
        self.cited.sort(key=lambda l: int(l[1:]))
        return "\n".join(out), warnings

    def citation_stats(self, raw_gherkin: str) -> dict:
        labels = [f"D{n}" for m in map(SOURCES_LINE.match, raw_gherkin.split("\n")) if m
                  for n in LABEL.findall(m.group(2))]
        valid = sum(1 for l in labels if l in self.labels)
        return {"citations": len(labels), "valid": valid,
                "validity": round(valid / len(labels), 3) if labels else None}

    # ── traceability ─────────────────────────────────────────────
    def sources(self, cited_only: bool = True) -> list:
        ps = [self.labels[l] for l in self.cited] if (cited_only and self.cited) else self.passages
        return [{"label": p.label, "doc": p.chunk.doc, "section": _short_section(p.chunk.section),
                 "lines": list(p.chunk.lines), "score": round(p.score, 4), "id": p.chunk.id}
                for p in ps]

    def to_dict(self) -> dict:
        return {"mode": self.mode, "passages": self.sources(cited_only=False), "cited": list(self.cited),
                "warnings": list(self.warnings), **self.stats}


def _short_section(section: str) -> str:
    """Drop the document title from the breadcrumb ("Carts API › Endpoints" → "Endpoints")."""
    parts = section.split(" › ")
    return " › ".join(parts[1:]) if len(parts) > 1 else section


def github_link(repo: str, ref: str, src: dict) -> str:
    a, b = src["lines"]
    anchor = f"#L{a}" if a == b else f"#L{a}-L{b}"
    plain = "?plain=1" if src["doc"].lower().endswith((".md", ".markdown")) else ""   # line anchors need the raw view
    return f"https://github.com/{repo}/blob/{ref}/{src['doc']}{plain}{anchor}"


def pr_section(sources: list, repo: str = "", ref: str = "main") -> str:
    if not sources:
        return ""
    lines = ["### Design sources"]
    for s in sources:
        name = f"`{s['doc']}` › {s['section']} (lines {s['lines'][0]}–{s['lines'][1]})"
        lines.append(f"- [{name}]({github_link(repo, ref, s)})" if repo else f"- {name}")
    return "\n".join(lines)


def story_line(sources: list) -> str:
    if not sources:
        return ""
    return "Design sources: " + "; ".join(f"{s['doc']} › {s['section']}" for s in sources)
