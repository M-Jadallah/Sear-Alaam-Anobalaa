"""Look up raw OpenITI marker occurrences independently of full-text search."""
from contextlib import closing
import re

from fastapi import APIRouter, HTTPException, Query

from .db import connect


def page_marker_router(db_path):
    router = APIRouter()

    @router.get("/api/page-markers")
    def page_markers(
        q: str = Query(min_length=1, max_length=40),
        source_id: int | None = Query(None, ge=1),
        page: int = Query(1, ge=1),
        page_size: int = Query(24, ge=1, le=100),
    ):
        match = re.fullmatch(r"PageV([0-9]+)P([0-9]+)", q.strip(), re.IGNORECASE)
        if not match:
            raise HTTPException(422, "أدخل علامة OpenITI كاملة، مثل PageV01P005.")
        marker = f"PageV{match[1]}P{match[2]}"
        with closing(connect(db_path)) as db:
            predicate = "m.raw_marker=?"
            args = [marker]
            if source_id is not None:
                predicate += " AND m.source_id=?"
                args.append(source_id)
            total = db.execute("SELECT COUNT(*) FROM page_markers m WHERE " + predicate, args).fetchone()[0]
            rows = db.execute(
                """SELECT m.id,m.source_id,m.raw_marker,m.source_line,m.is_placeholder,
                          m.source_char_offset AS source_char_start,m.source_char_end,
                          sc.id AS section_id,b.id AS biography_id,COALESCE(b.heading,sc.heading) AS heading
                   FROM (
                       SELECT * FROM page_markers m WHERE """ + predicate + """
                       ORDER BY source_id,source_char_offset,id LIMIT ? OFFSET ?
                   ) m
                   LEFT JOIN source_sections sc ON sc.source_id=m.source_id
                       AND sc.source_char_start<=m.source_char_offset AND sc.source_char_end>m.source_char_offset
                   LEFT JOIN biographies b ON b.section_id=sc.id
                   ORDER BY m.source_id,m.source_char_offset,m.id""",
                (*args, page_size, (page - 1) * page_size),
            )
            return {"items": [dict(row) for row in rows], "total": total, "page": page, "page_size": page_size}

    return router
