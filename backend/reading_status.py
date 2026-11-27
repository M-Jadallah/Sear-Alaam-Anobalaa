"""Read editorial coverage metadata without rendering a biography."""
from .topic_witnesses import has_pilot, witness_cte


def add_reading_status(db, rows):
    for row in rows:
        row.update(reading_status="source_only", uncertain_words=None, review_stage="automatic_candidates")
    if not rows:
        return rows
    ids = [row["id"] for row in rows]
    slots = ",".join("?" for _ in ids)
    source_reviewed = {
        row[0]
        for row in db.execute(
            """SELECT DISTINCT s.biography_id FROM topic_hits h JOIN segments s ON s.id=h.segment_id
                WHERE s.biography_id IN (""" + slots + ") AND h.review_status!='candidate'",
            ids,
        )
    }
    if not has_pilot(db):
        for row in rows:
            if row["id"] in source_reviewed:
                row["review_stage"] = "in_human_review"
        return rows
    valid = {row[0] for row in db.execute(
        """SELECT p.biography_id FROM pilot_documents p JOIN sources s ON s.id=p.source_id
           WHERE p.source_sha256=s.sha256 AND p.biography_id IN (""" + slots + ")", ids)}
    tables = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE name IN ('curation_diacritics','pilot_reading_overlays')")}
    vocalized = {}
    if len(tables) == 2:
        vocalized = dict(db.execute(
            """SELECT d.biography_id,(SELECT COUNT(*) FROM json_each(d.payload,'$.words') w
                      WHERE json_extract(w.value,'$.status')='uncertain')
                 FROM curation_diacritics d
                 JOIN pilot_reading_overlays r ON r.biography_id=d.biography_id AND r.revision=d.revision
                    AND r.source_id=d.source_id AND r.source_sha256=d.source_sha256
                 JOIN sources s ON s.id=d.source_id
                WHERE s.sha256=d.source_sha256 AND json_valid(d.payload) AND d.biography_id IN (""" + slots + ")", ids))
    coverage = {}
    witness_counts = {}
    if valid:
        valid_ids = sorted(valid)
        valid_slots = ",".join("?" for _ in valid_ids)
        coverage = {
            row[0]: (row[1], row[2] or 0)
            for row in db.execute(
                "SELECT biography_id,COUNT(*),SUM(human_checked) FROM pilot_coverage WHERE biography_id IN ("
                + valid_slots + ") GROUP BY biography_id",
                valid_ids,
            )
        }
        witness_counts = {
            row[0]: (row[1] or 0, row[2] or 0)
            for row in db.execute(
                witness_cte(db)
                + """SELECT biography_id,SUM(review_status='reviewed'),SUM(review_status='candidate')
                       FROM topic_witnesses WHERE biography_id IN (""" + valid_slots + ") GROUP BY biography_id",
                valid_ids,
            )
        }
    for row in rows:
        identifier = row["id"]
        if identifier in valid:
            row["reading_status"] = "vocalized" if identifier in vocalized else "editorial"
            row["uncertain_words"] = vocalized.get(identifier)
            total_cov, checked_cov = coverage.get(identifier, (0, 0))
            reviewed_w, pending_w = witness_counts.get(identifier, (0, 0))
            if total_cov > 0 and checked_cov == total_cov and pending_w == 0:
                row["review_stage"] = "human_reviewed"
            elif checked_cov > 0 or reviewed_w > 0:
                row["review_stage"] = "in_human_review"
            else:
                row["review_stage"] = "agent_audited_pending_human"
        elif identifier in source_reviewed:
            row["review_stage"] = "in_human_review"
    return rows


def editorial_count(db):
    if not has_pilot(db):
        return 0
    return db.execute(
        """SELECT COUNT(*) FROM pilot_documents p JOIN sources s ON s.id=p.source_id WHERE p.source_sha256=s.sha256"""
    ).fetchone()[0]
