"""A source-mapped OpenITI reading view; canonical text is never changed.

Only documented structural prefixes and known technical inline tags receive
special treatment. Unknown markup is ordinary, literal text, never HTML.
"""
from bisect import bisect_right
from contextlib import closing
from functools import lru_cache
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query

from .db import connect
from .topic_witnesses import has_pilot

RENDERER_VERSION = "openiti-reading-v1"
READING_WINDOW_CHARS = 8000
MAX_CACHED_READING_CHARS = 250000
CURATED_RAW_WINDOW_CHARS = 32000
_HEADING_PREFIX = re.compile(r"^###[ \t]*(?P<marker>\${1,2}(?!\$)|\|+)[ \t]*")
_PARAGRAPH_PREFIX = re.compile(r"^#[ \t]+")
_CONTINUATION_PREFIX = re.compile(r"^~~[ \t]*")
_INLINE = re.compile(r"PageV[0-9]+P[0-9]+|(?<!\w)ms[0-9]+(?!\w)|</span>")
_META_END = re.compile(r"(?m)^#META#Header#End#[ \t]*(?:\r?\n|$)")


def _plain_and_map(view, *, with_map=True):
    chunks, positions = [], []
    for block in view["blocks"]:
        visible = [run for run in block["runs"] if run["type"] in ("text", "virtual_space")]
        if not any(run["text"] for run in visible):
            continue
        if chunks:
            chunks.append("\n\n")
            if with_map:
                positions.extend([(block["source_char_start"], block["source_char_start"])] * 2)
        for run in visible:
            chunks.append(run["text"])
            start = run["source_char_start"]
            if not with_map:
                continue
            if run["type"] == "virtual_space":
                positions.extend([(start, start)] * len(run["text"]))
            else:
                positions.extend((start + index, start + index + 1) for index in range(len(run["text"])))
    return "".join(chunks), positions


def build_reading_view(text: str, source_start: int = 0, *, starts_at_line_start: bool | None = None):
    """Return a presentation AST whose ranges use absolute Unicode code points.

    An excerpt with a nonzero start is *not* assumed to start at a real source
    line boundary. Callers with source context may explicitly set that flag.
    Structural hidden spans plus literal runs partition the input exactly.
    virtual_space runs insert display separators at zero-width source positions.
    """
    if source_start < 0:
        raise ValueError("source_start must be nonnegative")
    if starts_at_line_start is None:
        starts_at_line_start = source_start == 0
    blocks, hidden = [], []
    current, pending, previous_kind = None, None, None

    def hide(start, end, reason):
        if end > start:
            hidden.append({"type": "technical", "reason": reason, "text": text[start:end],
                           "source_char_start": source_start + start, "source_char_end": source_start + end})

    def new_block(start, block_type="paragraph", level=None):
        block = {"id": "block-" + str(len(blocks) + 1), "type": block_type,
                 "source_char_start": source_start + start, "source_char_end": source_start + start, "runs": []}
        if level is not None:
            block["level"] = level
        blocks.append(block)
        return block

    def add_text(block, start, end):
        if end > start:
            block["runs"].append({"type": "text", "text": text[start:end],
                                  "source_char_start": source_start + start, "source_char_end": source_start + end})

    def add_space(block, at):
        previous = next((r["text"] for r in reversed(block["runs"]) if r["type"] in ("text", "virtual_space") and r["text"]), "")
        if previous and not previous[-1].isspace():
            block["runs"].append({"type": "virtual_space", "text": " ",
                                  "source_char_start": source_start + at, "source_char_end": source_start + at})

    def add_inline(block, start, end):
        cursor = start
        for match in _INLINE.finditer(text, start, end):
            add_text(block, cursor, match.start())
            raw = match.group()
            run = {"type": "page" if raw.startswith("PageV") else "annotation", "text": raw,
                   "source_char_start": source_start + match.start(), "source_char_end": source_start + match.end()}
            if run["type"] == "page":
                run.update(raw_marker=raw, is_unknown=raw == "PageV00P000", reference_status="raw_unverified")
            else:
                run["reason"] = "pagination_annotation" if raw.startswith("ms") else "exact_span_closer"
            block["runs"].append(run)
            cursor = match.end()
        add_text(block, cursor, end)

    # Hide metadata only when the actual source header is present and complete.
    # A #META# lookalike in running prose or an isolated excerpt stays literal.
    metadata_end = 0
    if source_start == 0 and text.lstrip("\ufeff").startswith("######OpenITI#"):
        meta_end = _META_END.search(text)
        if meta_end:
            metadata_end = meta_end.end()
    line_offset = 0
    for line_index, line_match in enumerate(re.finditer(r"[^\n]*(?:\n|$)", text)):
        line = line_match.group()
        if not line:
            continue
        line_start, line_end = line_offset, line_offset + len(line)
        content_end = line_end
        if line.endswith("\r\n"):
            content_end -= 2
        elif line.endswith("\n"):
            content_end -= 1
        content = text[line_start:content_end]
        if line_start < metadata_end and (content.startswith("#META#") or (line_start == 0 and content.lstrip("\ufeff") == "######OpenITI#")):
            if pending:
                if previous_kind == "raw" and current:
                    add_text(current, *pending)
                else:
                    hide(*pending, "line_break")
                pending = None
            hide(line_start, line_end, "metadata_header")
            current = None
            previous_kind = None
            line_offset = line_end
            continue
        anchored = bool(starts_at_line_start) if line_index == 0 else True
        heading = _HEADING_PREFIX.match(content) if anchored else None
        paragraph = _PARAGRAPH_PREFIX.match(content) if anchored else None
        continuation = _CONTINUATION_PREFIX.match(content) if anchored else None
        page_only = re.fullmatch(r"[ \t]*PageV[0-9]+P[0-9]+[ \t]*", content) is not None
        blank = not content.strip(" \t")
        kind = "heading" if heading else "paragraph" if paragraph else "continuation" if continuation else "page" if page_only else "raw"
        if blank:
            if pending:
                if previous_kind == "raw" and current:
                    add_text(current, *pending)
                else:
                    hide(*pending, "line_break")
                pending = None
            hide(line_start, line_end, "blank_line")
            current = None
            previous_kind = None
            line_offset = line_end
            continue
        if pending:
            if kind in ("continuation", "page"):
                hide(*pending, "continuation_line_break")
                if current:
                    add_space(current, line_start)
            elif kind in ("heading", "paragraph"):
                hide(*pending, "line_break")
            elif current:
                add_text(current, *pending)
            else:
                hide(*pending, "line_break")
            pending = None
        if kind in ("heading", "paragraph") or current is None:
            marker = heading.group("marker") if heading else None
            level = min(6, len(marker)) if marker and marker.startswith("|") else 2 if marker == "$$" else 1
            current = new_block(line_start, "heading" if heading else "paragraph", level if heading else None)
        prefix = heading or paragraph or continuation
        body_start = line_start
        if prefix:
            body_start += prefix.end()
            hide(line_start, body_start, "heading_prefix" if heading else "paragraph_prefix" if paragraph else "continuation_prefix")
        add_inline(current, body_start, content_end)
        current["source_char_end"] = source_start + line_end
        if content_end < line_end:
            pending = (content_end, line_end)
        previous_kind = kind
        line_offset = line_end
    if pending:
        if previous_kind == "raw" and current:
            add_text(current, *pending)
        else:
            hide(*pending, "line_break")
    spans = [(item["source_char_start"], item["source_char_end"]) for item in hidden]
    spans.extend((run["source_char_start"], run["source_char_end"]) for block in blocks for run in block["runs"] if run["type"] != "virtual_space")
    cursor = source_start
    complete = True
    for start, end in sorted(spans):
        if start != cursor or end <= start:
            complete = False
            break
        cursor = end
    complete = complete and cursor == source_start + len(text)
    result = {"renderer_version": RENDERER_VERSION, "source_char_start": source_start,
              "source_char_end": source_start + len(text), "blocks": blocks, "hidden": hidden,
              "coverage": {"source_chars": len(text), "accounted_chars": sum(end - start for start, end in spans), "complete": complete}}
    result["plain_text"] = _plain_and_map(result, with_map=False)[0]
    return result


def reading_plain_with_map(text: str, source_start: int = 0, *, starts_at_line_start: bool | None = None):
    return _plain_and_map(build_reading_view(text, source_start, starts_at_line_start=starts_at_line_start))


@lru_cache(maxsize=2)
def _window_source_view(text, start):
    # Canonical text and its absolute offset identify this immutable AST.
    return build_reading_view(text, start, starts_at_line_start=True)


def _reading_window(view, at, through):
    """Group complete mapped blocks into adjacent source ranges."""
    blocks = view["blocks"]
    start, end = view["source_char_start"], view["source_char_end"]
    positions = [start]
    block_indexes = [0]
    for index, block in enumerate(blocks):
        if index > block_indexes[-1] and block["source_char_end"] - positions[-1] > READING_WINDOW_CHARS:
            positions.append(block["source_char_start"])
            block_indexes.append(index)
    positions.append(end)
    block_indexes.append(len(blocks))
    total = len(positions) - 1
    if at is not None and not start <= at < end:
        at, through = None, None
    first = bisect_right(positions, at) - 1 if at is not None else 0
    last = first
    # A short witness may straddle a boundary. Load at most the adjoining
    # window as well so the complete witness can still be highlighted.
    if through is not None and last + 1 < total and positions[last + 1] < through <= positions[last + 2]:
        last += 1
    return positions[first], positions[last + 1], blocks[block_indexes[first]:block_indexes[last + 1]], {
        "first": first + 1,
        "last": last + 1,
        "total": total,
        "previous_at": positions[first - 1] if first else None,
        "next_at": positions[last + 1] if last + 1 < total else None,
    }


def _preceding_chars(db, positions):
    """Fetch only the single character before each positive offset, never the whole book."""
    result = {}
    fallback_by_source = {}
    for source_id, start in positions:
        if source_id is None or start is None or start <= 0:
            continue
        prev = start - 1
        row = db.execute(
            """SELECT SUBSTR(full_text, ? - source_char_start + 1, 1)
                 FROM source_sections
                WHERE source_id=? AND source_char_start<=? AND source_char_end>?
                ORDER BY source_char_start DESC LIMIT 1""",
            (prev, source_id, prev, prev),
        ).fetchone()
        if row is not None:
            result[(source_id, start)] = row[0]
        else:
            fallback_by_source.setdefault(source_id, []).append(start)
    for source_id, starts in fallback_by_source.items():
        # Batch fallback SUBSTR queries per source_id (e.g. if a fixture lacks source_sections).
        for chunk_start in range(0, len(starts), 64):
            chunk = starts[chunk_start:chunk_start + 64]
            columns = ",".join("SUBSTR(full_text, ?, 1)" for _ in chunk)
            row = db.execute("SELECT " + columns + " FROM sources WHERE id=?", (*chunk, source_id)).fetchone()
            if row is not None:
                for pos, value in zip(chunk, row):
                    result[(source_id, pos)] = value
    return result


def enrich_reading_views(db, result):
    """Add clean witness/context ASTs to a paginated result without changing it.

    Only the single preceding character of each needed offset is fetched via
    SQLite SUBSTR rather than materializing the full source text. Supplying
    context_char_start alongside text_original avoids the segment fallback query.
    All source text is read-only.
    """
    rows = result.get("items", [])
    missing_context = sorted({row["segment_id"] for row in rows if row.get("segment_id") is not None and row.get("context_char_start") is None})
    segments = {}
    if missing_context:
        placeholders = ",".join("?" for _ in missing_context)
        segments = {row["id"]: row for row in db.execute("SELECT id,source_char_start,text_original FROM segments WHERE id IN (" + placeholders + ")", missing_context)}
    needed_offsets = set()
    prepared = []
    for row in rows:
        original = row.get("evidence_text")
        if original is None:
            original = row.get("text_original")
        if original is None:
            original = row.get("mention_literal")
        start = row.get("source_char_start")
        if original is None or start is None:
            continue
        source_id = row.get("source_id")
        if source_id is not None and start > 0:
            needed_offsets.add((source_id, start))
        context = row.get("context_text", row.get("text_original"))
        context_start = row.get("context_char_start")
        fallback = segments.get(row.get("segment_id"))
        if context_start is None and fallback:
            context_start = fallback["source_char_start"]
            context = fallback["text_original"]
        has_context = context is not None and context_start is not None and (context != original or context_start != start)
        if has_context and source_id is not None and context_start > 0:
            needed_offsets.add((source_id, context_start))
        prepared.append((row, source_id, original, start, context if has_context else None, context_start if has_context else None))
    preceding = _preceding_chars(db, sorted(needed_offsets)) if needed_offsets else {}
    for row, source_id, original, start, context, context_start in prepared:
        anchored = start == 0 or preceding.get((source_id, start)) == "\n"
        row["reading_view"] = build_reading_view(original, start, starts_at_line_start=anchored)
        if context is not None and context_start is not None:
            anchored = context_start == 0 or preceding.get((source_id, context_start)) == "\n"
            row["context_reading_view"] = build_reading_view(context, context_start, starts_at_line_start=anchored)
    return result


def reading_router(db_path):
    router = APIRouter()

    def document_view(kind, document_id, *, window, at, through, mode, plain_only, added_diacritics):
        editorial = None
        if kind == "biography" and mode == "formatted" and (window or plain_only):
            from .pilot import presentation
            editorial = presentation(db_path, document_id)
            if editorial["status"] == "ready":
                if plain_only:
                    return {"plain_text": (editorial.get("vocalized_plain_text") if added_diacritics else None) or editorial["plain_text"]}
                editorial["reading_view"] = {key: editorial["reading_view"][key] for key in (
                    "renderer_version", "source_char_start", "source_char_end", "blocks",
                )}
                return {"presentation": editorial}
        table = "biographies" if kind == "biography" else "source_sections"
        with closing(connect(db_path)) as db:
            row = db.execute("SELECT id,source_id,heading,full_text,source_char_start,source_char_end FROM " + table + " WHERE id=?", (document_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "العنصر غير موجود")
            text = row["full_text"]
            offset = row["source_char_start"]
            if mode == "raw" and not window:
                return {"text_original": text}
            identity = dict(source_id=row["source_id"], heading=row["heading"], biography_id=document_id if kind == "biography" else None,
                            section_id=document_id if kind == "section" else None)
            if mode == "raw" and kind == "biography" and READING_WINDOW_CHARS < len(text) <= CURATED_RAW_WINDOW_CHARS and has_pilot(db):
                published = db.execute("""SELECT 1 FROM pilot_documents p JOIN sources s ON s.id=p.source_id
                    WHERE p.biography_id=? AND p.source_sha256=s.sha256""", (document_id,)).fetchone()
                if published:
                    return {**identity, "source_char_start": offset, "source_char_end": row["source_char_end"], "text_original": text,
                            "window": {"first": 1, "last": 1, "total": 1, "previous_at": None, "next_at": None}}
            view = (_window_source_view(text, offset) if window and READING_WINDOW_CHARS < len(text) <= MAX_CACHED_READING_CHARS
                    else build_reading_view(text, offset, starts_at_line_start=True))
            if plain_only and not window:
                return {"plain_text": view["plain_text"]}
            if not window:
                return {**view, **identity}
            start, end, blocks, pagination = _reading_window(view, at, through)
            result = {**identity, "source_char_start": start, "source_char_end": end, "window": pagination}
            if editorial and editorial.get("warning"):
                result["warning"] = editorial["warning"]
            if mode == "raw":
                return {**result, "text_original": text[start-offset:end-offset]}
            return {**result, "renderer_version": view["renderer_version"], "blocks": blocks}

    @router.get("/api/biographies/{biography_id}/reading-view")
    def biography_reading_view(biography_id: int, window: bool = False, at: int | None = Query(None, ge=0),
                               through: int | None = Query(None, ge=0), mode: Literal["formatted", "raw"] = "formatted",
                               plain_only: bool = False, added_diacritics: bool = True):
        return document_view("biography", biography_id, window=window, at=at, through=through, mode=mode,
                             plain_only=plain_only, added_diacritics=added_diacritics)

    @router.get("/api/sections/{section_id}/reading-view")
    def section_reading_view(section_id: int, window: bool = False, at: int | None = Query(None, ge=0),
                             through: int | None = Query(None, ge=0), mode: Literal["formatted", "raw"] = "formatted",
                             plain_only: bool = False):
        return document_view("section", section_id, window=window, at=at, through=through, mode=mode,
                             plain_only=plain_only, added_diacritics=False)

    @router.get("/api/sources/{source_id}/reading-view")
    def source_reading_view(source_id: int, start: int = Query(0, ge=0), end: int | None = Query(None, ge=0)):
        with closing(connect(db_path)) as db:
            row = db.execute("SELECT id,title,full_text,char_count FROM sources WHERE id=?", (source_id,)).fetchone()
            if row is None:
                raise HTTPException(404, "المصدر غير موجود")
            stop = min(end if end is not None else start + 20000, row["char_count"])
            if start > stop or stop - start > 100000:
                raise HTTPException(422, "نطاق القراءة غير صالح أو يتجاوز 100000 محرف")
            text = row["full_text"]
            anchored = start == 0 or text[start - 1] == "\n"
            result = build_reading_view(text[start:stop], start, starts_at_line_start=anchored)
            result.update(source_id=source_id, heading=row["title"], biography_id=None, section_id=None)
            return result

    return router
