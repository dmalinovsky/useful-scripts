#!/usr/bin/env python3
"""Slice, merge, and inspect Markdown translation glossaries for long web novels."""

import argparse
import dataclasses
import pathlib
import re
import sys

KEY_SPLIT_RE = re.compile(r"[,;/、()（）]+")
SEPARATOR_RE = re.compile(r"^\|[\s:\-|]+\|$")
LONG_ROW_LIMIT = 180


@dataclasses.dataclass
class Section:
    name: str
    header: list[str]
    rows: list[list[str]] = dataclasses.field(default_factory=list)


def split_row(line: str) -> list[str]:
    inner = line.strip()
    if inner.startswith("|"):
        inner = inner[1:]
    if inner.endswith("|"):
        inner = inner[:-1]
    return [cell.strip() for cell in inner.split("|")]


def format_row(cells: list[str]) -> str:
    return "| " + " | ".join(cells) + " |"


def extract_keys(cell: str) -> list[str]:
    cleaned = cell.replace("《", "").replace("》", "").replace("`", "")
    parts = [p.strip() for p in KEY_SPLIT_RE.split(cleaned) if p.strip()]
    long_keys = [p for p in parts if len(p) >= 2]
    return long_keys if long_keys else parts


def parse_glossary(text: str) -> tuple[str, list[Section]]:
    title = "# Glossary"
    sections: list[Section] = []
    cur: Section | None = None

    for raw_line in text.replace("\r\n", "\n").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("# ") and not sections and cur is None:
            title = line
            continue
        if line.startswith("## "):
            cur = Section(name=line[3:].strip(), header=[])
            sections.append(cur)
            continue
        if cur is None or not line.startswith("|"):
            continue
        if SEPARATOR_RE.match(line):
            continue
        cells = split_row(line)
        if not cur.header:
            cur.header = cells
        else:
            cur.rows.append(cells)

    return title, sections


def render_glossary(title: str, sections: list[Section]) -> str:
    parts: list[str] = [title]
    for sec in sections:
        if not sec.header:
            continue
        lines = [
            f"## {sec.name}",
            "",
            format_row(sec.header),
            "|" + "|".join("---" for _ in sec.header) + "|",
            *(format_row(row) for row in sec.rows),
        ]
        parts.append("\n".join(lines))
    return "\n\n".join(parts) + "\n"


def cmd_slice(args: argparse.Namespace) -> int:
    glossary_text = args.glossary.read_text(encoding="utf-8-sig")
    title, sections = parse_glossary(glossary_text)

    source_chunks: list[str] = []
    for src in args.sources:
        source_chunks.append(src.read_text(encoding="utf-8-sig"))
    source_text = "\n".join(source_chunks)

    core_names = {args.core_section.strip().lower(), "core"}
    out_sections: list[Section] = []
    core_count = 0
    matched_count = 0
    total_non_core = 0

    for sec in sections:
        if not sec.header:
            continue
        if sec.name.strip().lower() in core_names:
            out_sections.append(Section(name=sec.name, header=sec.header, rows=list(sec.rows)))
            core_count += len(sec.rows)
            continue

        total_non_core += len(sec.rows)
        kept = [row for row in sec.rows if row and any(k in source_text for k in extract_keys(row[0]))]
        matched_count += len(kept)
        if kept:
            out_sections.append(Section(name=sec.name, header=sec.header, rows=kept))

    rendered = render_glossary(title, out_sections)
    if args.out is not None:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(rendered, encoding="utf-8", newline="\n")
    else:
        sys.stdout.write(rendered)

    print(
        f"[slice] core={core_count}, matched={matched_count}/{total_non_core}, "
        f"bytes={len(rendered.encode('utf-8'))}",
        file=sys.stderr,
    )
    return 0


def cmd_merge(args: argparse.Namespace) -> int:
    title, master_sections = parse_glossary(args.glossary.read_text(encoding="utf-8-sig"))
    _, delta_sections = parse_glossary(args.delta.read_text(encoding="utf-8-sig"))

    sec_map = {sec.name.strip().lower(): sec for sec in master_sections}
    added = 0
    updated = 0

    for dsec in delta_sections:
        if not dsec.header:
            continue
        key = dsec.name.strip().lower()
        target = sec_map.get(key)
        if target is None:
            target = Section(name=dsec.name, header=list(dsec.header))
            master_sections.append(target)
            sec_map[key] = target

        expected_cols = len(target.header)
        row_index: dict[str, int] = {}
        for idx, existing in enumerate(target.rows):
            if not existing:
                continue
            row_index[existing[0].strip()] = idx
            ekeys = extract_keys(existing[0])
            if ekeys:
                row_index[ekeys[0]] = idx

        for row in dsec.rows:
            if len(row) != expected_cols:
                raise ValueError(
                    f"Section '{dsec.name}': expected {expected_cols} columns, got {len(row)}: {row!r}"
                )
            dkeys = extract_keys(row[0])
            match_idx = row_index.get(row[0].strip())
            if match_idx is None and dkeys:
                match_idx = row_index.get(dkeys[0])

            if match_idx is not None:
                target.rows[match_idx] = row
                updated += 1
            else:
                new_idx = len(target.rows)
                target.rows.append(row)
                row_index[row[0].strip()] = new_idx
                if dkeys:
                    row_index[dkeys[0]] = new_idx
                added += 1

    rendered = render_glossary(title, master_sections)
    out_path = args.out or args.glossary
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(rendered, encoding="utf-8", newline="\n")

    total_rows = sum(len(s.rows) for s in master_sections)
    print(
        f"[merge] added={added}, updated={updated}, total_rows={total_rows}, "
        f"bytes={len(rendered.encode('utf-8'))}"
    )
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    raw = args.glossary.read_bytes()
    text = raw.decode("utf-8-sig")
    _, sections = parse_glossary(text)
    lines = text.splitlines()

    print(f"File: {args.glossary}")
    print(f"Total: {len(raw)} bytes ({len(raw) / 1024:.1f} KB), {len(lines)} lines")
    all_rows: list[tuple[int, str, str]] = []
    for sec in sections:
        sec_bytes = sum(len(format_row(r).encode("utf-8")) for r in sec.rows)
        print(f"  ## {sec.name}: {len(sec.rows)} rows, {sec_bytes / 1024:.1f} KB")
        for row in sec.rows:
            line = format_row(row)
            all_rows.append((len(line), sec.name, line))

    all_rows.sort(key=lambda item: item[0], reverse=True)
    print("Top 5 longest rows:")
    for length, sec_name, line in all_rows[:5]:
        flag = " [LONG]" if length > LONG_ROW_LIMIT else ""
        preview = line if len(line) <= 140 else line[:137] + "..."
        print(f"  ({length} chars, {sec_name}){flag}: {preview}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Slice, merge, and inspect Markdown translation glossaries."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_slice = sub.add_parser("slice", help="Extract core rows plus rows whose keys match source chapters")
    p_slice.add_argument("glossary", type=pathlib.Path, help="Master glossary Markdown file")
    p_slice.add_argument("sources", nargs="+", type=pathlib.Path, help="Source chapter files to scan")
    p_slice.add_argument("-o", "--out", type=pathlib.Path, help="Output file path (default: stdout)")
    p_slice.add_argument("--core-section", default="Ядро", help="Section name always included in full")
    p_slice.set_defaults(func=cmd_slice)

    p_merge = sub.add_parser("merge", help="Deterministically merge a delta Markdown glossary into the master")
    p_merge.add_argument("glossary", type=pathlib.Path, help="Master glossary Markdown file")
    p_merge.add_argument("delta", type=pathlib.Path, help="Delta glossary Markdown file")
    p_merge.add_argument("-o", "--out", type=pathlib.Path, help="Output path (default: overwrite master)")
    p_merge.set_defaults(func=cmd_merge)

    p_stats = sub.add_parser("stats", help="Print size, row counts, and longest rows of a glossary")
    p_stats.add_argument("glossary", type=pathlib.Path, help="Glossary Markdown file")
    p_stats.set_defaults(func=cmd_stats)

    args = parser.parse_args()
    try:
        return args.func(args)
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
