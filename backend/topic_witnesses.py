"""Resolve public witnesses without rewriting proposal history."""


def has_pilot(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pilot_documents'").fetchone() is not None


PILOT_WITNESSES = """
pilot_links AS (
    SELECT e.*,
           (SELECT json_extract(j.value, '$.id')
              FROM pilot_events event, json_each(event.after_json, '$.canonical_after') j
             WHERE e.human_status='reviewed' AND e.agent_decision!='exclude'
               AND event.evidence_id=e.id AND event.actor_kind='human'
               AND json_extract(j.value, '$.review_status')='reviewed'
               AND json_extract(j.value, '$.segment_id')=e.segment_id
               AND json_extract(j.value, '$.topic_id')=e.topic_id
               AND json_extract(j.value, '$.source_char_start')=e.source_char_start
               AND json_extract(j.value, '$.source_char_end')=e.source_char_end
             ORDER BY event.id DESC LIMIT 1) AS approved_hit_id
      FROM pilot_evidence e
      JOIN pilot_documents p ON p.biography_id=e.biography_id AND p.source_id=e.source_id
      JOIN sources src ON src.id=e.source_id AND src.sha256=e.source_sha256 AND src.sha256=p.source_sha256
),
pilot_states AS (
    SELECT e.*, h.id AS canonical_hit_id, e.human_status AS human_decision,
           CASE
               WHEN e.agent_decision='exclude' OR h.id IS NULL THEN e.human_status
               WHEN e.approved_hit_id IS NULL AND h.review_status='candidate' AND e.human_status='rejected'
                    AND NOT EXISTS (
                        SELECT 1 FROM review_log generic
                        WHERE generic.entity_type='topic_hit' AND generic.entity_id=h.id
                          AND generic.id>(SELECT COALESCE(MAX(editorial.id),0) FROM review_log editorial
                              WHERE editorial.entity_type='pilot_topic' AND editorial.entity_id=e.id)
                    )
                   THEN 'rejected'
               WHEN h.review_status='candidate' THEN 'pending'
               ELSE h.review_status
           END AS linked_status,
           CASE WHEN h.id IS NULL OR
                (h.topic_id=e.topic_id AND h.source_char_start=e.source_char_start AND h.source_char_end=e.source_char_end)
                THEN 1 ELSE 0 END AS scope_matches
      FROM pilot_links e
      LEFT JOIN topic_hits h ON h.id=COALESCE(e.approved_hit_id, (
          SELECT exact.id FROM topic_hits exact
           WHERE exact.segment_id=e.segment_id AND exact.topic_id=e.topic_id
             AND exact.source_char_start=e.source_char_start AND exact.source_char_end=e.source_char_end
      ))
),
ranked_pilot_states AS (
    SELECT e.*, MAX(CASE WHEN e.scope_matches=1 AND e.agent_decision!='exclude' THEN
                         CASE e.linked_status WHEN 'reviewed' THEN 2 WHEN 'rejected' THEN 1 ELSE 0 END END)
                 OVER (PARTITION BY e.source_id,e.topic_id,e.source_char_start,e.source_char_end) AS authority_rank
      FROM pilot_states e
),
replaced_scopes AS (
    SELECT e.source_id,e.topic_id,e.source_char_start,e.source_char_end
      FROM pilot_states e WHERE e.approved_hit_id IS NOT NULL AND e.scope_matches=0
    UNION
    SELECT e.source_id,json_extract(event.before_json,'$.topic_id'),
           json_extract(event.before_json,'$.source_char_start'),
           json_extract(event.before_json,'$.source_char_end')
      FROM pilot_states e JOIN pilot_events event ON event.evidence_id=e.id
     WHERE e.approved_hit_id IS NOT NULL AND event.actor_kind='human'
       AND json_extract(event.after_json,'$.human_status')='reviewed'
       AND (json_extract(event.before_json,'$.topic_id')!=e.topic_id
         OR json_extract(event.before_json,'$.source_char_start')!=e.source_char_start
         OR json_extract(event.before_json,'$.source_char_end')!=e.source_char_end)
),
pilot_witnesses AS (
    SELECT e.*, (e.scope_matches=1 AND (replaced.source_id IS NULL OR e.canonical_hit_id IS NOT NULL)) AS scope_active,
      CASE
        WHEN e.scope_matches=0 OR e.agent_decision='exclude' THEN e.linked_status
        WHEN e.authority_rank=2 THEN 'reviewed'
        WHEN e.authority_rank=1 THEN 'rejected'
        ELSE 'pending' END AS witness_status
      FROM ranked_pilot_states e
      LEFT JOIN replaced_scopes replaced ON replaced.source_id=e.source_id AND replaced.topic_id=e.topic_id
       AND replaced.source_char_start=e.source_char_start AND replaced.source_char_end=e.source_char_end
),
public_pilot_witnesses AS (
    SELECT e.*, ROW_NUMBER() OVER (
        PARTITION BY e.source_id,e.topic_id,e.source_char_start,e.source_char_end
        ORDER BY (e.witness_status='reviewed') DESC, (e.agent_decision='supported') DESC, e.id
    ) AS duplicate_rank
      FROM pilot_witnesses e
     WHERE e.scope_active=1 AND e.agent_decision!='exclude' AND e.witness_status!='rejected'
       AND (e.agent_decision='supported' OR e.witness_status='reviewed')
)
"""


def witness_cte(db):
    """Combine canonical and eligible editorial evidence by source, topic and exact range."""
    pilot = has_pilot(db)
    prefix = PILOT_WITNESSES + "," if pilot else ""
    # Older pilot rejections could leave an exact canonical candidate behind.
    state = """CASE WHEN h.review_status='candidate' AND EXISTS (
        SELECT 1 FROM pilot_witnesses e
        WHERE e.canonical_hit_id=h.id AND e.scope_matches=1 AND e.witness_status='rejected'
          AND e.agent_decision!='exclude'
    ) THEN 'rejected' ELSE h.review_status END""" if pilot else "h.review_status"
    editorial = """
        UNION ALL
        SELECT e.canonical_hit_id,e.id,e.topic_id,e.segment_id,e.source_id,e.biography_id,
               e.source_char_start,e.source_char_end,
               CASE e.witness_status WHEN 'pending' THEN 'candidate' ELSE e.witness_status END
          FROM public_pilot_witnesses e WHERE e.duplicate_rank=1
    """ if pilot else ""
    return "WITH " + prefix + """
    all_witnesses AS (
        SELECT h.id AS hit_id,NULL AS pilot_evidence_id,h.topic_id,h.segment_id,s.source_id,s.biography_id,
               h.source_char_start,h.source_char_end,""" + state + """ AS review_status
          FROM topic_hits h JOIN segments s ON s.id=h.segment_id
        """ + editorial + """
    ),
    ranked_witnesses AS (
        SELECT *,ROW_NUMBER() OVER (
            PARTITION BY source_id,topic_id,source_char_start,source_char_end
            ORDER BY CASE review_status WHEN 'reviewed' THEN 0 WHEN 'rejected' THEN 1 ELSE 2 END,
                     (pilot_evidence_id IS NULL),COALESCE(hit_id,pilot_evidence_id)
        ) AS witness_rank
        FROM all_witnesses
    ),
    topic_witnesses AS (
        SELECT * FROM ranked_witnesses WHERE witness_rank=1
    )
    """


def pilot_evidence_outside(db, segment_id, start, end):
    return has_pilot(db) and db.execute(
        """SELECT 1 FROM pilot_evidence
            WHERE segment_id=? AND (source_char_start<? OR source_char_end>?) LIMIT 1""",
        (segment_id, start, end),
    ).fetchone()
