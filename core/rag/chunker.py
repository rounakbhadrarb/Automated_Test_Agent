#!/usr/bin/env python3
"""
chunker.py — Structure-aware chunking of Markdown design documents.

A document is split into sections at headings (#, ##, ###). Inside a section the text is split
into blocks (paragraph, list, table, code fence) and the blocks are packed into chunks of about
`target_tokens`. Tables and code blocks are never cut in the middle; a table that is larger than
`max_tokens` is split by rows and every part repeats the header. Consecutive text chunks of the
same section overlap by roughly `overlap_tokens` (whole sentences).
"""
import hashlib
import re
from dataclasses import dataclass, field, asdict

HEADING = re.compile(r"^(#{1,3})\s+(.+?)\s*#*\s*$")
FENCE = re.compile(r"^\s*(```|~~~)")
SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z`*(\[])")


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


@dataclass
class Chunk:
    id: str
    doc: str
    section: str
    module: str
    text: str
    lines: tuple
    sha: str = ""
    tokens: int = 0
    kind: str = "text"

    def __post_init__(self):
        self.lines = tuple(self.lines)
        self.sha = self.sha or hashlib.sha256(self.indexed_text().encode()).hexdigest()[:16]
        self.tokens = self.tokens or estimate_tokens(self.text)

    def indexed_text(self) -> str:
        """Text used for matching: heading breadcrumb + body, so heading words count too."""
        return f"{self.section}\n{self.text}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["lines"] = list(self.lines)
        return d

    @staticmethod
    def from_dict(d: dict) -> "Chunk":
        return Chunk(**d)


@dataclass
class _Block:
    kind: str            # paragraph | list | table | code
    lines: list          # raw text lines
    start: int           # 1-based line number of the first line
    end: int = 0
    extra: dict = field(default_factory=dict)

    @property
    def text(self) -> str:
        return "\n".join(self.lines).strip()


def read_front_matter(text: str) -> tuple[dict, str, int]:
    """Return (front-matter dict, body, number of lines consumed). Only simple `key: value` pairs."""
    if not text.startswith("---\n"):
        return {}, text, 0
    end = text.find("\n---", 4)
    if end < 0:
        return {}, text, 0
    meta = {}
    for line in text[4:end].splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            meta[k.strip().lower()] = v.strip().strip("'\"")
    consumed = text[: end + 4].count("\n") + 1
    return meta, text[end + 4:].lstrip("\n"), consumed


def _sections(lines: list, offset: int):
    """Yield (breadcrumb list, [(line_no, text)]) for each heading section."""
    crumbs, body, in_code = [], [], False
    section_start_crumbs = []
    for i, line in enumerate(lines, start=offset + 1):
        if FENCE.match(line):
            in_code = not in_code
        m = None if in_code else HEADING.match(line)
        if m:
            if body:
                yield section_start_crumbs, body
            level = len(m.group(1))
            crumbs = crumbs[: level - 1] + [m.group(2).strip()]
            section_start_crumbs, body = list(crumbs), []
        else:
            body.append((i, line))
    if body:
        yield section_start_crumbs, body


def _blocks(body: list) -> list:
    blocks, cur, in_code = [], None, False

    def close():
        nonlocal cur
        if cur and cur.text:
            blocks.append(cur)
        cur = None

    for no, line in body:
        stripped = line.strip()
        if in_code:
            cur.lines.append(line)
            cur.end = no
            if FENCE.match(line):
                in_code = False
                close()
            continue
        if FENCE.match(line):
            close()
            cur = _Block("code", [line], no, no)
            in_code = True
            continue
        if not stripped:
            if cur and cur.kind != "list":
                close()
            elif cur:
                cur.lines.append(line)      # blank line inside a list: keep the list together
            continue
        kind = ("table" if stripped.startswith("|")
                else "list" if re.match(r"^([*+-]|\d+[.)])\s", stripped) or (cur and cur.kind == "list" and line.startswith(" "))
                else "paragraph")
        if cur is None or cur.kind != kind:
            close()
            cur = _Block(kind, [], no)
        cur.lines.append(line)
        cur.end = no
    if cur and in_code:
        cur.end = cur.end or cur.start
    close()
    return blocks


def _split_table(block: _Block, max_tokens: int) -> list:
    rows = block.lines
    if len(rows) < 3 or estimate_tokens(block.text) <= max_tokens:
        return [block]
    header, sep, body = rows[:2], rows[2:], rows[2:]
    if not re.match(r"^\s*\|?\s*:?-{3,}", rows[1]):
        header, body = rows[:1], rows[1:]
    parts, cur, start = [], [], block.start + len(header)
    for offset, row in enumerate(body):
        candidate = header + cur + [row]
        if cur and estimate_tokens("\n".join(candidate)) > max_tokens:
            parts.append(_Block("table", header + cur, start, start + len(cur) - 1))
            cur, start = [], block.start + len(header) + offset
        cur.append(row)
    if cur:
        parts.append(_Block("table", header + cur, start, start + len(cur) - 1))
    return parts


def _split_paragraph(block: _Block, max_tokens: int) -> list:
    if estimate_tokens(block.text) <= max_tokens:
        return [block]
    sentences = SENTENCE_END.split(block.text)
    parts, cur = [], []
    for s in sentences:
        if cur and estimate_tokens(" ".join(cur + [s])) > max_tokens:
            parts.append(_Block("paragraph", [" ".join(cur)], block.start, block.end))
            cur = []
        cur.append(s)
    if cur:
        parts.append(_Block("paragraph", [" ".join(cur)], block.start, block.end))
    return parts


def _tail_sentences(text: str, tokens: int) -> str:
    """Last whole sentences of `text` that fit in `tokens` (used for overlap)."""
    out = []
    for s in reversed(SENTENCE_END.split(text)):
        if estimate_tokens(" ".join([s] + out)) > tokens:
            break
        out.insert(0, s)
    return " ".join(out)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "section"


def chunk_markdown(text: str, doc: str, module: str = "*", target_tokens: int = 350,
                   max_tokens: int = 600, overlap_tokens: int = 50, min_tokens: int = 25) -> list:
    """Split one Markdown document into Chunks.

    A section shorter than `min_tokens` (e.g. an "Owner / Status" line under the title) is not
    emitted on its own but carried into the first chunk of the next section of the same document.
    """
    meta, body, consumed = read_front_matter(text)
    module = meta.get("module", module)
    lines = body.split("\n")
    title = next((HEADING.match(l).group(2) for l in lines if HEADING.match(l)), doc)
    chunks = []
    carry = None                                  # (text, first line) of a too-small section
    sections = list(_sections(lines, consumed))

    for s_no, (crumbs, section_body) in enumerate(sections):
        crumbs = crumbs or [title]
        if crumbs[0] != title:
            crumbs = [title] + crumbs
        section = " › ".join(crumbs)
        blocks = []
        for b in _blocks(section_body):
            if b.kind == "table":
                blocks += _split_table(b, max_tokens)
            elif b.kind in ("paragraph", "list"):
                blocks += _split_paragraph(b, max_tokens)
            else:
                blocks.append(b)

        if blocks and s_no < len(sections) - 1 and \
                sum(estimate_tokens(b.text) for b in blocks) < min_tokens and \
                not any(b.kind in ("table", "code") for b in blocks):
            text = "\n\n".join(b.text for b in blocks)
            carry = (f"{carry[0]}\n\n{text}" if carry else text, carry[1] if carry else blocks[0].start)
            continue

        group, overlap = [], ""
        n = 0

        def flush():
            nonlocal group, overlap, n
            if not group:
                return
            nonlocal carry
            parts = ([carry[0]] if carry else []) + ([overlap] if overlap else []) + [b.text for b in group]
            kind = group[0].kind if len(group) == 1 and not carry else "mixed"
            start = carry[1] if carry else group[0].start
            carry = None
            chunks.append(Chunk(id=f"{doc}#{_slug(crumbs[-1])}#{n}", doc=doc, section=section,
                                module=module, text="\n\n".join(parts),
                                lines=(start, max(b.end or b.start for b in group)), kind=kind))
            n += 1
            last = group[-1]
            overlap = _tail_sentences(last.text, overlap_tokens) if last.kind == "paragraph" and overlap_tokens else ""
            if overlap == last.text:
                overlap = ""
            group = []

        for b in blocks:
            size = estimate_tokens(b.text) + sum(estimate_tokens(g.text) for g in group)
            if group and size > target_tokens:
                flush()
            if b.kind in ("table", "code"):
                overlap = ""
            group.append(b)
        flush()
    return chunks


if __name__ == "__main__":
    import sys
    from pathlib import Path
    for path in sys.argv[1:]:
        for c in chunk_markdown(Path(path).read_text(), path):
            print(f"--- {c.id}  [{c.kind}] lines {c.lines[0]}-{c.lines[1]}  ~{c.tokens} tok  module={c.module}")
            print(f"    {c.section}")
            print("    " + c.text[:160].replace("\n", "\n    "))
