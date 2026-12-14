#!/usr/bin/env python3
"""Join soft-wrapped prose lines in Markdown files; preserve fences, tables, code."""

from __future__ import annotations

import re
import sys
from pathlib import Path

LIST_RE = re.compile(r"^(\s*)([-*+]|\d+\.)\s+")
CONTINUATION_RE = re.compile(r"^(\s{2,}|\t)\S")


def reflow_block(lines: list[str]) -> list[str]:
    if not lines:
        return []
    if any(line.strip().startswith("|") for line in lines if line.strip()):
        return lines
    if len(lines) == 1 and re.match(r"^#{1,6}\s", lines[0]):
        return lines
    if lines[0].strip().startswith(">"):
        return lines

    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        m = LIST_RE.match(line)
        if m:
            parts = [line.strip()]
            i += 1
            while i < len(lines):
                nxt = lines[i]
                if LIST_RE.match(nxt) or not CONTINUATION_RE.match(nxt):
                    break
                parts.append(nxt.strip())
                i += 1
            indent = m.group(1)
            marker = m.group(2)
            body = " ".join(parts[1:]) if len(parts) > 1 else ""
            first = parts[0]
            rest = first[len(indent) + len(marker) :].strip()
            if body:
                rest = f"{rest} {body}".strip()
            out.append(f"{indent}{marker} {rest}")
            continue

        if re.match(r"^#{1,6}\s", line):
            out.append(line)
            i += 1
            continue

        prose = [line.strip()]
        i += 1
        while i < len(lines):
            nxt = lines[i]
            if (
                LIST_RE.match(nxt)
                or re.match(r"^#{1,6}\s", nxt)
                or nxt.strip().startswith("|")
                or nxt.strip().startswith(">")
            ):
                break
            if CONTINUATION_RE.match(nxt):
                prose.append(nxt.strip())
                i += 1
                continue
            if not nxt.strip():
                break
            prose.append(nxt.strip())
            i += 1
        out.append(re.sub(r"  +", " ", " ".join(prose)))
    return out


def reflow_markdown(text: str) -> str:
    lines = text.splitlines()
    out: list[str] = []
    in_fence = False
    block: list[str] = []

    def flush_block() -> None:
        nonlocal block
        if not block:
            return
        out.extend(reflow_block(block))
        block = []

    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            flush_block()
            out.append(line)
            in_fence = not in_fence
            continue
        if in_fence:
            out.append(line)
            continue
        if stripped == "":
            flush_block()
            if out and out[-1] != "":
                out.append("")
            continue
        if re.match(r"^---+$", stripped):
            flush_block()
            out.append(line)
            continue
        block.append(line)

    flush_block()
    while out and out[-1] == "":
        out.pop()
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


def main() -> int:
    roots = [Path(p) for p in sys.argv[1:]] or [Path("docs")]
    paths = sorted(p for root in roots for p in root.rglob("*.md"))
    for path in paths:
        original = path.read_text(encoding="utf-8")
        updated = reflow_markdown(original)
        if updated != original:
            path.write_text(updated, encoding="utf-8")
            print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())