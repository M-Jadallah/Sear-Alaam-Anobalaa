"""Derived full-text search over visible OpenITI text."""
import re
import sqlite3
import unicodedata

from .normalization import normalize_arabic, normalize_with_map
from .biography_titles import index_titles

VERSION = 2
TECHNICAL = re.compile(r"PageV[0-9]+P[0-9]+|(?<!\w)ms[0-9]+(?!\w)|</span>")
PAGE_TAIL = re.compile(r"PageV[0-9]+P[0-9]+(?:[ \t]+ms[0-9]+)?\s*\Z")
NEXT_PARAGRAPH = re.compile(r"# [ \t]*")
NEW_REPORT = re.compile(r"^(?:[وف])?(?:قال(?:ت|وا)?|قلت|حدث(?:نا|ني)|اخبر(?:نا|ني)|سمعت|ذكر|روي)\b")
END_PUNCTUATION = re.compile(r"[.!؟؛:…][\s)\]»\"']*\Z")


def _mask(text):
    return TECHNICAL.sub(lambda m: " " * len(m.group()), text)


def _bridge(previous, following):
    if previous is None or previous["source_char_end"] != following["source_char_start"]:
        return None
    left, right = previous["text_original"], following["text_original"]
    if not PAGE_TAIL.search(left) or not NEXT_PARAGRAPH.match(right):
        return None
    clean_left, clean_right = _mask(left), _mask(right)
    meaningful_tail = clean_left.rstrip().rstrip("~").rstrip()
    if END_PUNCTUATION.search(meaningful_tail):
        return None
    left_normalized = normalize_arabic(clean_left)
    right_normalized = normalize_arabic(clean_right)
    if not left_normalized or not right_normalized or NEW_REPORT.match(right_normalized):
        return None
    before = " ".join(left_normalized.split()[-29:])
    after = " ".join(right_normalized.split()[:29])
    return before + " " + after, len(before)


def phrase_across(text, boundary, needle):
    """Match whole tokens with at least one token on either side of a bridge."""
    if not boundary or not needle or " " not in needle:
        return None
    for match in re.finditer(r"(?<!\S)(?=" + re.escape(needle) + r"(?!\S))", text):
        if match.start() < boundary < match.start() + len(needle):
            return match.start()
    return None


def _install_bridge(db, previous, following):
    if previous is None:
        return
    bridge = _bridge(previous, following) if following is not None else None
    if bridge:
        text, boundary = bridge
        db.execute("INSERT INTO lexical_bridges_fts(rowid,normalized_text,boundary,right_id) VALUES (?,?,?,?)",
                   (previous["id"], text, boundary, following["id"]))


def _checkpoint(db):
    db.commit()
    try:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    except sqlite3.Error:
        pass


def index_source(db, source_id, *, batch_size=0):
    index_titles(db, source_id)
    if batch_size > 0:
        _checkpoint(db)
    previous = None
    if batch_size <= 0:
        rows = db.execute("""
            SELECT id,section_id,source_char_start,source_char_end,text_original
              FROM segments WHERE source_id=? ORDER BY section_id,segment_ordinal
        """, (source_id,))
        for row in rows:
            db.execute("INSERT INTO lexical_segments_fts(rowid,normalized_text) VALUES (?,?)",
                       (row["id"], normalize_arabic(_mask(row["text_original"]))))
            if previous is not None and previous["section_id"] == row["section_id"]:
                _install_bridge(db, previous, row)
            previous = row
        return
    last_section = -1
    last_ordinal = -1
    while True:
        batch = db.execute("""
            SELECT id,section_id,segment_ordinal,source_char_start,source_char_end,text_original
              FROM segments
             WHERE source_id=? AND (section_id>? OR (section_id=? AND segment_ordinal>?))
             ORDER BY section_id,segment_ordinal LIMIT ?
        """, (source_id, last_section, last_section, last_ordinal, batch_size)).fetchall()
        if not batch:
            break
        db.execute("BEGIN IMMEDIATE")
        for row in batch:
            db.execute("INSERT INTO lexical_segments_fts(rowid,normalized_text) VALUES (?,?)",
                       (row["id"], normalize_arabic(_mask(row["text_original"]))))
            if previous is not None and previous["section_id"] == row["section_id"]:
                _install_bridge(db, previous, row)
            previous = row
        last_section = batch[-1]["section_id"]
        last_ordinal = batch[-1]["segment_ordinal"]
        _checkpoint(db)


def ensure_index(db, *, batch_size=5000):
    if index_ready(db):
        return
    db.execute("BEGIN IMMEDIATE")
    if db.execute("SELECT 1 FROM lexical_index_versions WHERE version=?", (VERSION,)).fetchone():
        db.commit()
        return
    db.execute("DELETE FROM lexical_segments_fts")
    db.execute("DELETE FROM lexical_bridges_fts")
    db.execute("DELETE FROM biography_titles_fts")
    db.execute("DELETE FROM biography_title_annotations")
    source_ids = [row["id"] for row in db.execute("SELECT id FROM sources ORDER BY id").fetchall()]
    _checkpoint(db)
    for source_id in source_ids:
        index_source(db, source_id, batch_size=batch_size)
    db.execute("BEGIN IMMEDIATE")
    db.execute("DELETE FROM lexical_index_versions")
    db.execute("INSERT INTO lexical_index_versions(version) VALUES (?)", (VERSION,))
    _checkpoint(db)


def index_ready(db):
    return bool(db.execute("SELECT 1 FROM sqlite_master WHERE name='lexical_index_versions'").fetchone()
                and db.execute("SELECT 1 FROM lexical_index_versions WHERE version=?", (VERSION,)).fetchone())


def update_segment(db, segment_id):
    row = db.execute("SELECT section_id,segment_ordinal,text_original FROM segments WHERE id=?", (segment_id,)).fetchone()
    db.execute("DELETE FROM lexical_segments_fts WHERE rowid=?", (segment_id,))
    db.execute("INSERT INTO lexical_segments_fts(rowid,normalized_text) VALUES (?,?)",
               (segment_id, normalize_arabic(_mask(row["text_original"]))))
    ordinal = row["segment_ordinal"]
    neighbors = {r["segment_ordinal"]: r for r in db.execute(
        "SELECT * FROM segments WHERE section_id=? AND segment_ordinal BETWEEN ? AND ?",
        (row["section_id"], ordinal - 1, ordinal + 1),
    )}
    for start in (ordinal - 1, ordinal):
        if previous := neighbors.get(start):
            db.execute("DELETE FROM lexical_bridges_fts WHERE rowid=?", (previous["id"],))
            _install_bridge(db, previous, neighbors.get(start + 1))


def text_query(fts, phrase):
    matches = """
        SELECT rowid id,rowid segment_id,NULL right_id,rank score
          FROM lexical_segments_fts WHERE lexical_segments_fts MATCH ?
    """
    args = [fts]
    if phrase and " " in phrase:
        matches += """
            UNION ALL
            SELECT -rowid,rowid,right_id,rank FROM lexical_bridges_fts
             WHERE lexical_bridges_fts MATCH ? AND lexical_phrase_across(normalized_text,boundary,?) IS NOT NULL
        """
        args.extend((fts, phrase))
    return """
        WITH matches AS (""" + matches + """)
        SELECT m.id,s.id segment_id,s.source_id,s.section_id,s.biography_id,COALESCE(b.heading,sc.heading) heading,
               s.text_original,s.source_char_start,s.source_char_end,s.page_marker,
               'keyword_candidate' match_type,s.segmentation_status review_status,
               r.text_original AS bridge_right
          FROM matches m JOIN segments s ON s.id=m.segment_id
          JOIN source_sections sc ON sc.id=s.section_id
          LEFT JOIN biographies b ON b.id=s.biography_id
          LEFT JOIN segments r ON r.id=m.right_id
         ORDER BY m.score,s.id,m.id
    """, args


def narrow_bridges(items, phrase):
    for row in items:
        right = row.pop("bridge_right", None)
        if right is None:
            continue
        left = row["text_original"]
        original = left + right
        normalized, positions = normalize_with_map(_mask(original))
        boundary = len(normalize_arabic(_mask(left)))
        match = phrase_across(normalized, boundary, phrase)
        if match is None:
            raise ValueError("Lexical bridge was selected without its source phrase")
        a = positions[match][0]
        b = positions[match + len(phrase) - 1][1]
        while b < len(original) and unicodedata.category(original[b]).startswith("M"):
            b += 1
        offset = row["source_char_start"]
        row.update(text_original=original[a:b], source_char_start=offset + a, source_char_end=offset + b,
                   context_text=original, context_char_start=offset, context_char_end=offset + len(original))
