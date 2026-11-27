"""Original OpenITI reference ranges for readers and evidence."""


def marker_at(db, source_id, offset):
    previous = db.execute(
        """SELECT raw_marker,source_char_offset,source_char_end FROM page_markers
           WHERE source_id=? AND source_char_offset<=? ORDER BY source_char_offset DESC LIMIT 1""",
        (source_id, offset),
    ).fetchone()
    if previous and offset < previous["source_char_end"]:
        return previous
    return db.execute(
        """SELECT raw_marker,source_char_offset,source_char_end FROM page_markers
           WHERE source_id=? AND source_char_offset>=? ORDER BY source_char_offset LIMIT 1""",
        (source_id, offset),
    ).fetchone()


def reference_row(db, row):
    source_id, start, end = (row[key] for key in ("source_id", "source_char_start", "source_char_end"))
    first = marker_at(db, source_id, start)
    last = marker_at(db, source_id, max(start, end - 1))
    row["first_page_marker"] = first["raw_marker"] if first else None
    row["last_page_marker"] = last["raw_marker"] if last else None
    row["page_marker"] = row["first_page_marker"] if row["first_page_marker"] != "PageV00P000" else None
    row["page_marker_crossed"] = (first["source_char_offset"] if first else None) != (last["source_char_offset"] if last else None)
    row["page_reference_status"] = "raw_unverified"
    if "source_sha256" not in row:
        row["source_sha256"] = db.execute("SELECT sha256 FROM sources WHERE id=?", (source_id,)).fetchone()[0]
    if row.get("biography_id") is not None and "source_ordinal" not in row:
        row["source_ordinal"] = db.execute(
            "SELECT source_ordinal FROM biographies WHERE id=?", (row["biography_id"],),
        ).fetchone()[0]
    return row
