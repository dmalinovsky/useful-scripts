#!/usr/bin/env python3
"""Convert a combined UTF-8 .txt book or a directory of numbered chapter .txt files to FictionBook 2.0 (.fb2 / .fb2.zip)."""

import argparse
import datetime
import pathlib
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from xml.sax.saxutils import escape

ITALIC_FOOTNOTE_DEF_RE = re.compile(
    r"^\s*\*\[(\d+)\]\s*(?:Прим\.\s*пер\.:\s*)?(.+?)\*\s*$"
)
PLAIN_FOOTNOTE_DEF_RE = re.compile(
    r"^\s*\[(\d+)\]\s+(?:Прим\.\s*пер\.:\s*)?(.+?)\s*$"
)
INLINE_REF_RE = re.compile(r"\[(\d+)\]")
STANDALONE_SYS_RE = re.compile(r"^\[[^\[\]]+\]$")
SCENE_BREAK_RE = re.compile(r"^\s*(?:\*{3,}|\*\s+\*\s+\*)\s*$")
ELLIPSIS_BREAK_RE = re.compile(r"^\s*(?:…+|\.{3,})\s*$")

FB2_NS = "http://www.gribuser.ru/xml/fictionbook/2.0"
XLINK_NS = "http://www.w3.org/1999/xlink"


def parse_footnote_def(line: str) -> tuple[str, str] | None:
    """Parse a footnote definition line, stripping optional Markdown italics and 'Прим. пер.:' prefix."""
    m = ITALIC_FOOTNOTE_DEF_RE.match(line) or PLAIN_FOOTNOTE_DEF_RE.match(line)
    if not m:
        return None
    return m.group(1), m.group(2).strip()


def normalize_text(raw_text: str) -> str:
    return raw_text.replace("\r\n", "\n").replace("\r", "\n")


def load_chapters(
    input_path: pathlib.Path, start: int | None, end: int | None
) -> list[tuple[str, list[str]]]:
    """Load chapters from either a directory of numbered <N>.txt files or a blank-line-delimited .txt file."""
    if not input_path.exists():
        raise FileNotFoundError(f"Input path does not exist: {input_path}")

    if input_path.is_dir():
        files = sorted(
            (p for p in input_path.iterdir() if p.is_file() and p.suffix == ".txt" and p.stem.isdigit()),
            key=lambda p: int(p.stem),
        )
        if start is not None:
            files = [p for p in files if int(p.stem) >= start]
        if end is not None:
            files = [p for p in files if int(p.stem) <= end]
        if not files:
            raise ValueError(f"No matching numbered .txt chapter files found in {input_path}")

        chapters: list[tuple[str, list[str]]] = []
        for p in files:
            text = normalize_text(p.read_text(encoding="utf-8-sig")).rstrip("\n")
            lines = text.split("\n")
            if len(lines) < 2:
                raise ValueError(f"Chapter file {p} must have a title and at least one body line")
            if any(line == "" for line in lines):
                raise ValueError(f"Chapter file {p} contains an internal blank line")
            chapters.append((f"ch_{int(p.stem)}", lines))
        return chapters

    text = normalize_text(input_path.read_text(encoding="utf-8-sig")).strip("\n")
    if not text:
        raise ValueError(f"Input file is empty: {input_path}")

    blocks = re.split(r"\n{2,}", text)
    indexed = list(enumerate(blocks, 1))
    if start is not None:
        indexed = [(i, b) for i, b in indexed if i >= start]
    if end is not None:
        indexed = [(i, b) for i, b in indexed if i <= end]
    if not indexed:
        raise ValueError(f"No chapters matched range start={start}, end={end} in {input_path}")

    chapters = []
    for idx, block in indexed:
        lines = block.split("\n")
        if len(lines) < 2:
            raise ValueError(f"Chapter block {idx} must have a title and at least one body line")
        chapters.append((f"ch_{idx}", lines))
    return chapters


def render_inline_with_notes(
    line: str,
    ch_id: str,
    note_defs: dict[str, str],
    used_local_notes: set[str],
    global_notes: list[tuple[int, str]],
) -> str:
    """Escape a paragraph line and convert inline [k] markers into FB2 <a type='note'> links."""
    parts: list[str] = []
    pos = 0
    for m in INLINE_REF_RE.finditer(line):
        local_num = m.group(1)
        if local_num not in note_defs:
            raise ValueError(f"{ch_id}: inline reference [{local_num}] has no matching footnote definition")
        if local_num in used_local_notes:
            raise ValueError(f"{ch_id}: duplicate inline reference [{local_num}]")
        if m.start() > pos:
            parts.append(escape(line[pos : m.start()]))
        used_local_notes.add(local_num)
        global_idx = len(global_notes) + 1
        global_notes.append((global_idx, note_defs[local_num]))
        parts.append(f'<a l:href="#n_{global_idx}" type="note">[{global_idx}]</a>')
        pos = m.end()
    if pos < len(line):
        parts.append(escape(line[pos:]))
    return "".join(parts)


def build_fb2_xml(
    chapters: list[tuple[str, list[str]]],
    title: str,
    author: str,
    genre: str,
    lang: str,
    src_lang: str | None,
    notes_title: str,
    book_id: str,
) -> tuple[bytes, dict[str, int]]:
    """Build FictionBook 2.0 UTF-8 LF XML bytes from loaded chapters."""
    chapter_sections: list[str] = []
    global_notes: list[tuple[int, str]] = []
    cite_count = 0
    subtitle_count = 0

    for ch_id, lines in chapters:
        ch_title = lines[0].strip()
        note_defs: dict[str, str] = {}
        body_lines: list[str] = []
        for line in lines[1:]:
            parsed_note = parse_footnote_def(line)
            if parsed_note is not None:
                local_num, note_text = parsed_note
                if local_num in note_defs:
                    raise ValueError(f"{ch_id}: duplicate footnote definition [{local_num}]")
                note_defs[local_num] = note_text
            else:
                body_lines.append(line)

        while body_lines and ELLIPSIS_BREAK_RE.match(body_lines[-1]):
            body_lines.pop()

        used_local_notes: set[str] = set()
        sec_lines = [
            f'<section id="{ch_id}">',
            f"<title><p>{escape(ch_title)}</p></title>",
        ]
        for line in body_lines:
            if SCENE_BREAK_RE.match(line) or ELLIPSIS_BREAK_RE.match(line):
                subtitle_count += 1
                sec_lines.append("<subtitle>* * *</subtitle>")
            elif STANDALONE_SYS_RE.match(line):
                cite_count += 1
                sec_lines.append(f"<cite><p>{escape(line)}</p></cite>")
            else:
                rendered = render_inline_with_notes(
                    line, ch_id, note_defs, used_local_notes, global_notes
                )
                sec_lines.append(f"<p>{rendered}</p>")
        sec_lines.append("</section>")

        unused = sorted(set(note_defs) - used_local_notes, key=int)
        if unused:
            raise ValueError(f"{ch_id}: unreferenced footnote definition(s): {unused}")
        chapter_sections.append("\n".join(sec_lines))

    today = datetime.date.today().isoformat()
    src_lang_xml = [f"<src-lang>{escape(src_lang)}</src-lang>"] if src_lang else []
    notes_body_xml: list[str] = []
    if global_notes:
        note_sections = [
            "\n".join(
                [
                    f'<section id="n_{idx}">',
                    f"<title><p>{idx}</p></title>",
                    f"<p>{escape(note_text)}</p>",
                    "</section>",
                ]
            )
            for idx, note_text in global_notes
        ]
        notes_body_xml = [
            '<body name="notes">',
            f"<title><p>{escape(notes_title)}</p></title>",
            *note_sections,
            "</body>",
        ]

    xml_parts = [
        '<?xml version="1.0" encoding="utf-8"?>',
        f'<FictionBook xmlns="{FB2_NS}" xmlns:l="{XLINK_NS}">',
        "<description>",
        "<title-info>",
        f"<genre>{escape(genre)}</genre>",
        f"<author><nickname>{escape(author)}</nickname></author>",
        f"<book-title>{escape(title)}</book-title>",
        f"<lang>{escape(lang)}</lang>",
        *src_lang_xml,
        "</title-info>",
        "<document-info>",
        "<author><nickname>txt-to-fb2</nickname></author>",
        "<program-used>txt-to-fb2.py</program-used>",
        f'<date value="{today}">{today}</date>',
        f"<id>{escape(book_id)}</id>",
        "<version>1.0</version>",
        "</document-info>",
        "</description>",
        "<body>",
        f"<title><p>{escape(title)}</p></title>",
        *chapter_sections,
        "</body>",
        *notes_body_xml,
        "</FictionBook>",
    ]
    xml_bytes = ("\n".join(xml_parts) + "\n").encode("utf-8")
    stats = {
        "chapters": len(chapter_sections),
        "notes": len(global_notes),
        "cites": cite_count,
        "subtitles": subtitle_count,
    }
    return xml_bytes, stats


def validate_fb2(xml_bytes: bytes, expected_ch_ids: list[str], expected_notes: int) -> dict[str, int]:
    """Validate serialized FB2 XML structure, chapter IDs, scene breaks, and 1-to-1 footnote links."""
    if xml_bytes.startswith(b"\xef\xbb\xbf"):
        raise ValueError("FB2 starts with UTF-8 BOM")
    text = xml_bytes.decode("utf-8")
    if "\r" in text:
        raise ValueError("FB2 contains CR line endings")

    root = ET.fromstring(xml_bytes)
    ns = {"fb": FB2_NS, "l": XLINK_NS}
    bodies = root.findall("fb:body", ns)
    main_body = next((b for b in bodies if b.attrib.get("name") is None), None)
    notes_body = next((b for b in bodies if b.attrib.get("name") == "notes"), None)
    if main_body is None:
        raise ValueError("Missing main <body>")

    ch_sections = main_body.findall("fb:section", ns)
    actual_ch_ids = [s.attrib.get("id") for s in ch_sections]
    if actual_ch_ids != expected_ch_ids:
        raise ValueError(f"Chapter IDs mismatch: got {len(actual_ch_ids)}, expected {len(expected_ch_ids)}")

    leftover_breaks = [
        p.text
        for p in main_body.findall(".//fb:p", ns)
        if p.text is not None and (SCENE_BREAK_RE.match(p.text) or ELLIPSIS_BREAK_RE.match(p.text))
    ]
    if leftover_breaks:
        raise ValueError(f"Leftover scene-break <p> elements: {leftover_breaks[:5]}")

    note_links = main_body.findall(".//fb:a[@type='note']", ns)
    link_targets = [a.attrib.get(f"{{{XLINK_NS}}}href", "") for a in note_links]

    if expected_notes == 0:
        if notes_body is not None:
            raise ValueError("Unexpected <body name='notes'> for book with zero footnotes")
        if link_targets:
            raise ValueError(f"Unexpected note links in body: {link_targets[:5]}")
        note_count = 0
    else:
        if notes_body is None:
            raise ValueError("Missing <body name='notes'>")
        note_sections = notes_body.findall("fb:section", ns)
        note_ids = [f"#{s.attrib.get('id', '')}" for s in note_sections]
        expected_note_ids = [f"#n_{i}" for i in range(1, expected_notes + 1)]
        if note_ids != expected_note_ids:
            raise ValueError(f"Note section IDs not sequential: {note_ids[:5]}")
        if link_targets != note_ids:
            raise ValueError("Note links do not match note sections 1-to-1")
        note_count = len(note_sections)

    return {
        "chapters": len(ch_sections),
        "notes": note_count,
        "cites": len(main_body.findall(".//fb:cite", ns)),
        "subtitles": len(main_body.findall(".//fb:subtitle", ns)),
    }


def make_slug(name: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", name).strip("-").lower()
    return slug or "book-fb2"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert a combined UTF-8 .txt book or a directory of numbered chapter .txt files to FictionBook 2.0 (.fb2 / .fb2.zip)."
    )
    parser.add_argument("input", type=pathlib.Path, help="Combined .txt file or directory of numbered <N>.txt files")
    parser.add_argument("-o", "--out", type=pathlib.Path, help="Output .fb2.zip or .fb2 path (default: <input>.fb2.zip)")
    parser.add_argument("--title", help="Book title (default: input stem)")
    parser.add_argument("--author", default="Неизвестный автор", help="Author nickname")
    parser.add_argument("--genre", default="prose_contemporary", help="FB2 genre tag")
    parser.add_argument("--lang", default="ru", help="Book language code")
    parser.add_argument("--src-lang", help="Optional source language code (e.g. zh, en, ja, ko)")
    parser.add_argument("--notes-title", default="Примечания переводчика", help="Title for the FB2 notes body")
    parser.add_argument("--id", dest="book_id", help="FB2 document ID (default: slug of input stem)")
    parser.add_argument("--start", type=int, help="Optional start chapter number (1-based index for single file)")
    parser.add_argument("--end", type=int, help="Optional end chapter number (1-based index for single file)")
    args = parser.parse_args()

    out_path = args.out or args.input.with_name(f"{args.input.stem}.fb2.zip")
    if not (out_path.name.endswith(".fb2.zip") or out_path.name.endswith(".fb2")):
        print(f"ERROR: --out must end with .fb2.zip or .fb2, got {out_path}", file=sys.stderr)
        return 1

    title = args.title or args.input.stem
    book_id = args.book_id or make_slug(args.input.stem)

    chapters = load_chapters(args.input, args.start, args.end)
    expected_ch_ids = [ch_id for ch_id, _ in chapters]
    xml_bytes, stats = build_fb2_xml(
        chapters=chapters,
        title=title,
        author=args.author,
        genre=args.genre,
        lang=args.lang,
        src_lang=args.src_lang,
        notes_title=args.notes_title,
        book_id=book_id,
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.name.endswith(".fb2.zip"):
        arcname = out_path.name[:-4]
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
            zf.writestr(arcname, xml_bytes)
        with zipfile.ZipFile(out_path, "r") as zf:
            names = zf.namelist()
            if names != [arcname]:
                raise ValueError(f"Expected single root member {[arcname]}, got {names}")
            checked_bytes = zf.read(arcname)
    else:
        out_path.write_bytes(xml_bytes)
        checked_bytes = out_path.read_bytes()

    verified = validate_fb2(checked_bytes, expected_ch_ids, stats["notes"])
    print(
        f"[OK] {out_path}: bytes={out_path.stat().st_size}, fb2_bytes={len(checked_bytes)}, "
        f"chapters={verified['chapters']}, notes={verified['notes']}, "
        f"cites={verified['cites']}, subtitles={verified['subtitles']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
