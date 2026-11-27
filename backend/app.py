"""FastAPI read and review API for the local source-preserving library."""
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse
import json
import os
import sqlite3

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from .db import DEFAULT_DB, DEFAULT_SOURCE, connect, initialize
from .normalization import normalize_arabic, fts_query
from .reading import reading_router, enrich_reading_views
from .reading_status import add_reading_status, editorial_count
from .references import reference_row
from .lexical_search import narrow_bridges, text_query, update_segment
from .page_markers import page_marker_router
from .person_names import credible_alias, display_name, name_lookup
from .smart_search import smart_router
from .semantic import semantic_status
from .pilot import WITNESS_DETAILS, enrich_witnesses, pilot_router
from .curation import curation_router
from .auth import Auth, AuthSettings, reviewer_name
from .topic_witnesses import pilot_evidence_outside, witness_cte


class Review(BaseModel):
    model_config = ConfigDict(extra="forbid")
    review_status: Literal["candidate", "reviewed", "rejected"]
    reviewer: str = Field(default="مراجع محلي", min_length=1, max_length=100)
    note: str = Field(default="", max_length=3000)
    topic_id: int | None = None
    person_id: int | None = None
    source_char_start: int | None = None
    source_char_end: int | None = None

class SegmentReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_char_start: int
    source_char_end: int
    segment_type: Literal["paragraph", "saying", "story", "unverified_excerpt"] = "paragraph"
    reviewer: str = Field(default="مراجع محلي", min_length=1, max_length=100)
    note: str = Field(default="", max_length=3000)

class ManualTopicHit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic_id: int
    source_char_start: int
    source_char_end: int
    review_status: Literal["candidate", "reviewed"] = "reviewed"
    reviewer: str = Field(default="مراجع محلي", min_length=1, max_length=100)
    note: str = Field(default="", max_length=3000)


class IdentityLinkReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    other_person_id: int = Field(ge=1)
    review_status: Literal["reviewed", "retracted"]
    biography_id: int | None = None
    source_char_start: int | None = None
    source_char_end: int | None = None
    reviewer: str = Field(min_length=1, max_length=100)
    note: str = Field(min_length=1, max_length=3000)


class AliasReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    alias: str = Field(min_length=1, max_length=200)
    review_status: Literal["reviewed", "rejected", "candidate"]
    evidence_biography_id: int | None = Field(None, ge=1)
    source_char_start: int | None = Field(None, ge=0)
    source_char_end: int | None = Field(None, ge=1)
    reviewer: str = Field(min_length=1, max_length=100)
    note: str = Field(min_length=1, max_length=3000)


def _one(db, sql, args=()):
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise HTTPException(404, "العنصر غير موجود")
    return dict(row)


def _list(db, sql, args=(), page=1, page_size=24):
    count = db.execute("SELECT COUNT(*) FROM (" + sql + ")", args).fetchone()[0]
    items = [dict(row) for row in db.execute(sql + " LIMIT ? OFFSET ?", (*args, page_size, (page-1)*page_size))]
    return {"items": items, "total": count, "page": page, "page_size": page_size}


SOURCE_SUMMARY_FIELDS = """id,title,source_url,file_name,sha256,byte_count,char_count,metadata,
    edition_note,license_note,page_policy,parser_version,is_synthetic,imported_at"""


def _source_summary(row):
    if not row:
        return None
    source = dict(row)
    source.pop("full_text", None)
    source["metadata"] = json.loads(source["metadata"])
    source["known_missing_parts"] = "ملف OpenITI يذكر نقص أجزاء من PageV01P376 وPageV01P385 واضطراب ترقيم الأجزاء الثلاثة الأولى؛ يلزم التحقيق." if source["sha256"] == "7ae7f691ffe236f5b888f5dfdf18becd9e5ea17ab6b5851528db5efd333886c0" else None
    return source


def _witness_page_markers(db, result):
    for row in result["items"]:
        reference_row(db, row)
    return enrich_reading_views(db, result)


def create_app(db_path=None, source_path=None):
    database = Path(db_path or os.environ.get("SIYAR_DB", DEFAULT_DB))
    source_file = Path(source_path or os.environ.get("SIYAR_SOURCE", DEFAULT_SOURCE))
    settings = AuthSettings.from_environment(database)
    if not settings.production:
        initialize(database)
    app = FastAPI(title="موسوعة سير أعلام النبلاء", version="1.0.0")
    app.state.db_path = database
    auth = Auth(settings)
    app.state.auth = auth
    auth.install(app)
    if auth.settings.production:
        async def bound_database_threads():
            import anyio.to_thread
            # Source reads materialize the canonical text. Bound concurrent
            # SQLite handlers as well as inference on the shared 2GB server.
            anyio.to_thread.current_default_thread_limiter().total_tokens = 2
        app.router.add_event_handler("startup", bound_database_threads)
    app.include_router(reading_router(database))
    app.include_router(page_marker_router(database))
    app.include_router(smart_router(database))
    app.include_router(pilot_router(database))
    app.include_router(curation_router(database))

    @contextmanager
    def session():
        if auth.settings.production and not database.is_file():
            raise HTTPException(503, "قاعدة المكتبة غير مهيأة بعد؛ يلزم تشغيل خدمة التهيئة (init).")
        connection = connect(database)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    @app.get("/api/health")
    def health():
        return {"status": "ok", "mode": "production" if auth.settings.production else "local", "semantic_ai": semantic_status(database)["ready"], "generative_ai": False}

    @app.get("/api/live")
    async def live():
        return {"status": "alive"}

    @app.get("/api/ready")
    def ready():
        from .deployment import verify_library
        if auth.settings.production and not database.is_file():
            raise HTTPException(503, "قاعدة المكتبة غير مهيأة بعد؛ يلزم تشغيل خدمة التهيئة (init).")
        try:
            verify_library(database, source_file, full=False)
            state = semantic_status(database)
            return {"status": "ready", "semantic_ready": state["ready"], "semantic_status": state["status"]}
        except (OSError, ValueError, sqlite3.Error) as error:
            raise HTTPException(503, "بيانات المصدر غير جاهزة: " + str(error)) from error

    @app.get("/api/stats")
    def stats():
        with session() as db:
            counts = {}
            for key, table in (("sources","sources"),("biographies","biographies"),("people","people"),("segments","segments"),("mentions","person_mentions")):
                counts[key] = db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0]
            topic_counts = dict(db.execute(witness_cte(db) +
                "SELECT review_status,COUNT(*) FROM topic_witnesses GROUP BY review_status").fetchall())
            counts["topic_hits"] = sum(topic_counts.values())
            counts["topics"] = db.execute("SELECT COUNT(*) FROM topics WHERE parent_id IS NOT NULL").fetchone()[0]
            counts["categories"] = db.execute("SELECT COUNT(*) FROM topics WHERE parent_id IS NULL").fetchone()[0]
            counts["pending_topics"] = topic_counts.get("candidate", 0)
            counts["reviewed_topics"] = topic_counts.get("reviewed", 0)
            counts["pending_mentions"] = db.execute("SELECT COUNT(*) FROM person_mentions WHERE identity_review_status='candidate'").fetchone()[0]
            counts["reviewed_mentions"] = db.execute("SELECT COUNT(*) FROM person_mentions WHERE identity_review_status='reviewed'").fetchone()[0]
            counts["reviewed"] = counts["reviewed_topics"] + counts["reviewed_mentions"]
            counts["pending"] = counts["pending_topics"] + counts["pending_mentions"]
            counts["pending_segments"] = db.execute("SELECT COUNT(*) FROM segments WHERE segmentation_status='candidate'").fetchone()[0]
            counts["pending_people"] = db.execute("SELECT COUNT(*) FROM people WHERE identity_review_status='candidate'").fetchone()[0]
            counts["pending_scope"] = "topic_hits_and_person_mentions; segmentation and identities have separate counters"
            counts["page_markers"] = db.execute("SELECT COUNT(*) FROM page_markers").fetchone()[0]
            counts["sections"] = db.execute("SELECT COUNT(*) FROM source_sections").fetchone()[0]
            counts["editorial_biographies"] = editorial_count(db)
            counts["source_missing"] = counts["sources"] == 0
            counts["source_file_exists"] = source_file.is_file()
            counts["source"] = _source_summary(db.execute("SELECT " + SOURCE_SUMMARY_FIELDS + " FROM sources ORDER BY id DESC LIMIT 1").fetchone())
            if counts["source"]:
                source_id = counts["source"]["id"]
                chars = db.execute("SELECT COALESCE(SUM(source_char_end-source_char_start),0) FROM source_sections WHERE source_id=?", (source_id,)).fetchone()[0]
                counts["source"]["coverage"] = {"stored_chars": counts["source"]["char_count"], "partition_chars": chars, "partition_complete": chars == counts["source"]["char_count"], "semantic_coverage_claimed": False}
            counts["warning"] = "المصدر غير مستورد. اختر data/source.mARkdown الأصلي من OpenITI ثم شغّل أمر الاستيراد." if counts["source_missing"] else "الفهرسة اللفظية مرشحة للمراجعة؛ لا تدل على شمول موضوعات الكتاب أو حسم هويات الأعلام."
            return counts

    @app.get("/api/sources")
    def sources():
        with session() as db:
            items = [_source_summary(row) for row in db.execute("SELECT " + SOURCE_SUMMARY_FIELDS + " FROM sources ORDER BY id DESC")]
            return {"items":items,"total":len(items),"page":1,"page_size":len(items)}

    @app.get("/api/sources/{source_id}/text")
    def source_text(source_id: int, start: int = Query(0,ge=0), end: int | None = Query(None,ge=0)):
        with session() as db:
            row = _one(db,"SELECT id,full_text,char_count FROM sources WHERE id=?",(source_id,))
            stop = min(end if end is not None else start+20000, row["char_count"])
            if start > stop or stop-start > 100000:
                raise HTTPException(422,"نطاق القراءة غير صالح أو يتجاوز 100000 محرف")
            return {"source_id":source_id,"source_char_start":start,"source_char_end":stop,"text_original":row["full_text"][start:stop],"total_chars":row["char_count"]}

    @app.get("/api/categories")
    def categories():
        with session() as db:
            sql = witness_cte(db) + """,
                hits AS (SELECT c.parent_id,COUNT(*) hit_count FROM topic_witnesses h
                         JOIN topics c ON c.id=h.topic_id WHERE h.review_status!='rejected' GROUP BY c.parent_id)
                SELECT t.id,t.name,(SELECT COUNT(*) FROM topics c WHERE c.parent_id=t.id) topic_count,
                       COALESCE(hits.hit_count,0) hit_count
                  FROM topics t LEFT JOIN hits ON hits.parent_id=t.id WHERE t.parent_id IS NULL ORDER BY t.id
            """
            return _list(db,sql,page_size=100)

    @app.get("/api/topics")
    def topics(category_id: int | None = None,q: str = Query("",max_length=300),page: int=Query(1,ge=1),page_size: int=Query(100,ge=1,le=100)):
        with session() as db:
            sql = witness_cte(db) + """,
                hits AS (SELECT topic_id,COUNT(*) hit_count,SUM(review_status='reviewed') reviewed_count
                           FROM topic_witnesses WHERE review_status!='rejected' GROUP BY topic_id)
                SELECT t.*,COALESCE(hits.hit_count,0) hit_count,COALESCE(hits.reviewed_count,0) reviewed_count
                  FROM topics t LEFT JOIN hits ON hits.topic_id=t.id WHERE t.parent_id IS NOT NULL
            """
            args=[]
            if category_id is not None: sql += " AND t.parent_id=?"; args.append(category_id)
            if q:sql+=" AND arabic_normalize(t.name) LIKE ?";args.append("%"+normalize_arabic(q)+"%")
            result = _list(db,sql+" ORDER BY t.id",args,page,page_size)
            return result

    evidence_sql = "SELECT h.*,w.review_status effective_review_status,t.name topic_name,s.source_id,s.biography_id,s.section_id,s.text_original,s.source_char_start context_char_start,COALESCE(b.heading,sc.heading) heading,b.subject_person_id FROM topic_hits h JOIN topics t ON t.id=h.topic_id JOIN segments s ON s.id=h.segment_id LEFT JOIN biographies b ON b.id=s.biography_id JOIN source_sections sc ON sc.id=s.section_id JOIN all_witnesses w ON w.hit_id=h.id AND w.pilot_evidence_id IS NULL"
    mentions_sql = "SELECT m.*,s.text_original,s.source_char_start context_char_start,COALESCE(b.heading,sc.heading) heading,p.canonical_name FROM person_mentions m JOIN segments s ON s.id=m.segment_id LEFT JOIN biographies b ON b.id=m.biography_id JOIN source_sections sc ON sc.id=m.section_id LEFT JOIN people p ON p.id=m.person_id"
    title_fields = "t.label title_label,t.kind title_label_kind,t.source_char_start title_label_start,t.source_char_end title_label_end"
    biography_fields = ("b.id,b.source_id,b.section_id,b.subject_person_id,b.source_ordinal,b.heading,"
                        "b.source_char_start,b.source_char_end,b.first_page_marker,b.last_page_marker,b.extraction_status")

    @app.get("/api/topics/{topic_id}/evidence")
    def topic_evidence(topic_id:int,status:Literal["all","candidate","reviewed","rejected"]="all",page:int=Query(1,ge=1),page_size:int=Query(24,ge=1,le=100)):
        with session() as db:
            topic=_one(db,"SELECT * FROM topics WHERE id=? AND parent_id IS NOT NULL",(topic_id,))
            sql=witness_cte(db)+WITNESS_DETAILS+" WHERE w.topic_id=?";args=[topic_id]
            if status!="all":sql+=" AND w.review_status=?";args.append(status)
            result=_list(db,sql+" ORDER BY w.source_id,w.source_char_start,w.source_char_end",args,page,page_size)
            enrich_witnesses(db,result["items"])
            result["topic"]=topic
            return _witness_page_markers(db,result)

    @app.get("/api/biographies")
    def biographies(q:str=Query("",max_length=300),page:int=Query(1,ge=1),page_size:int=Query(24,ge=1,le=100)):
        with session() as db:
            sql="SELECT " + biography_fields + "," + title_fields + " FROM biographies b LEFT JOIN biography_title_annotations t ON t.biography_id=b.id"
            args=[]
            if q:sql+=" WHERE COALESCE(t.normalized_heading,b.normalized_heading) LIKE ?";args.append("%"+normalize_arabic(q)+"%")
            result = _list(db,sql+" ORDER BY b.source_id,b.source_ordinal",args,page,page_size)
            add_reading_status(db,result["items"])
            return result

    @app.get("/api/biographies/{biography_id}")
    def biography(biography_id:int, include_text:bool=True):
        with session() as db:
            fields = biography_fields + (",b.full_text" if include_text else "")
            row=_one(db,"SELECT "+fields+","+title_fields+" FROM biographies b LEFT JOIN biography_title_annotations t ON t.biography_id=b.id WHERE b.id=?",(biography_id,))
            row["source"]=_source_summary(db.execute("SELECT "+SOURCE_SUMMARY_FIELDS+" FROM sources WHERE id=?",(row["source_id"],)).fetchone())
            row["segments_count"]=db.execute("SELECT COUNT(*) FROM segments WHERE biography_id=?",(biography_id,)).fetchone()[0]
            row["previous_id"]=db.execute("SELECT MAX(id) FROM biographies WHERE source_id=? AND id<?",(row["source_id"],biography_id)).fetchone()[0]
            row["next_id"]=db.execute("SELECT MIN(id) FROM biographies WHERE source_id=? AND id>?",(row["source_id"],biography_id)).fetchone()[0]
            add_reading_status(db,[row])
            return row

    @app.get("/api/biographies/{biography_id}/segments")
    def biography_segments(biography_id:int,page:int=Query(1,ge=1),page_size:int=Query(100,ge=1,le=100)):
        with session() as db:
            _one(db,"SELECT id FROM biographies WHERE id=?",(biography_id,))
            return _list(db,"SELECT id,source_id,section_id,biography_id,segment_ordinal,text_original,source_char_start,source_char_end,segment_type,segmentation_status,page_marker FROM segments WHERE biography_id=? ORDER BY segment_ordinal",(biography_id,),page,page_size)

    @app.get("/api/sections")
    def sections(page:int=Query(1,ge=1),page_size:int=Query(24,ge=1,le=100)):
        with session() as db:
            return _list(db,"SELECT id,source_id,source_ordinal,heading,section_kind,source_char_start,source_char_end FROM source_sections WHERE section_kind!='biography' ORDER BY id",page=page,page_size=page_size)

    @app.get("/api/sections/{section_id}")
    def section(section_id:int, include_text:bool=True):
        with session() as db:
            fields = "id,source_id,source_ordinal,heading,section_kind,source_char_start,source_char_end" + (",full_text" if include_text else "")
            row=_one(db,"SELECT "+fields+" FROM source_sections WHERE id=?",(section_id,))
            row["source"]=_source_summary(db.execute("SELECT "+SOURCE_SUMMARY_FIELDS+" FROM sources WHERE id=?",(row["source_id"],)).fetchone())
            reference_row(db, row)
            row["previous_id"]=db.execute("SELECT MAX(id) FROM source_sections WHERE source_id=? AND id<?",(row["source_id"],section_id)).fetchone()[0]
            row["next_id"]=db.execute("SELECT MIN(id) FROM source_sections WHERE source_id=? AND id>?",(row["source_id"],section_id)).fetchone()[0]
            return row

    @app.get("/api/people")
    def people(q:str=Query("",max_length=300),page:int=Query(1,ge=1),page_size:int=Query(24,ge=1,le=100)):
        with session() as db:
            sql="""SELECT p.*,b.id biography_id,b.heading biography_heading,b.source_ordinal biography_ordinal
                     FROM people p
                     LEFT JOIN biographies b ON b.id=(SELECT MIN(id) FROM biographies WHERE subject_person_id=p.id)"""
            args=[]
            if q:
                sql += """ WHERE person_name_lookup(p.canonical_name) LIKE ?
                    OR EXISTS(SELECT 1 FROM person_aliases a WHERE a.person_id=p.id AND a.review_status!='rejected'
                        AND person_name_lookup(a.alias) LIKE ?
                        AND (a.review_status='reviewed' OR credible_person_alias(p.canonical_name,a.alias)))"""
                args = ["%" + name_lookup(q) + "%"] * 2
            result=_list(db,sql+" ORDER BY p.id",args,page,page_size)
            for row in result["items"]:
                row["display_name"] = display_name(row["canonical_name"])
                assigned=db.execute("SELECT COUNT(*) FROM person_mentions WHERE person_id=? AND identity_review_status!='rejected'",(row["id"],)).fetchone()[0]
                candidates=db.execute("""SELECT COUNT(*) FROM mention_candidates mc
                    JOIN person_mentions m ON m.id=mc.mention_id WHERE mc.person_id=?
                    AND m.person_id IS NULL AND m.identity_review_status!='rejected'
                    AND credible_person_alias(?,m.matched_alias)""",(row["id"],row["canonical_name"])).fetchone()[0]
                row["mention_count"]=assigned+candidates
            return result

    @app.get("/api/people/{person_id}")
    def person(person_id:int, include_rejected: bool = False):
        with session() as db:
            row=_one(db,"SELECT * FROM people WHERE id=?",(person_id,))
            row["display_name"] = display_name(row["canonical_name"])
            status_clause = "" if include_rejected else " AND a.review_status!='rejected'"
            aliases = [
                dict(r)
                for r in db.execute(
                    """SELECT a.*,b.heading evidence_biography_heading,b.source_ordinal evidence_biography_ordinal
                         FROM person_aliases a
                         LEFT JOIN biographies b ON b.id=a.evidence_biography_id
                        WHERE a.person_id=?""" + status_clause + " ORDER BY a.id",
                    (person_id,),
                )
                if r["review_status"] in ("reviewed", "rejected") or credible_alias(row["canonical_name"], r["alias"])
            ]
            return {"person":row,"biographies":[dict(r) for r in db.execute("SELECT b.id,b.heading,b.source_id,b.source_ordinal,b.source_char_start,b.source_char_end,b.first_page_marker,b.last_page_marker,b.extraction_status,"+title_fields+" FROM biographies b LEFT JOIN biography_title_annotations t ON t.biography_id=b.id WHERE b.subject_person_id=? ORDER BY b.source_ordinal",(person_id,))],"aliases":aliases}

    def enrich_mentions(db,result):
        for row in result["items"]:
            row["candidates"]=[dict(p, display_name=display_name(p["canonical_name"])) for p in db.execute(
                """SELECT p.id,p.canonical_name,b.id biography_id,b.heading biography_heading,b.source_ordinal biography_ordinal
                     FROM mention_candidates mc JOIN people p ON p.id=mc.person_id
                     LEFT JOIN biographies b ON b.id=(SELECT MIN(id) FROM biographies WHERE subject_person_id=p.id)
                    WHERE mc.mention_id=? AND (p.id=? OR credible_person_alias(p.canonical_name,?)) ORDER BY p.id""",
                (row["id"],row["person_id"],row["matched_alias"]))]
            row["review_status"]=row["identity_review_status"]
        return _witness_page_markers(db,result)

    @app.get("/api/people/{person_id}/mentions")
    def person_mentions(person_id:int,status:Literal["all","candidate","reviewed","rejected"]="all",page:int=Query(1,ge=1),page_size:int=Query(24,ge=1,le=100)):
        with session() as db:
            owner=_one(db,"SELECT canonical_name FROM people WHERE id=?",(person_id,))
            sql=mentions_sql+""" WHERE (m.person_id=? OR (m.person_id IS NULL AND EXISTS(
                SELECT 1 FROM mention_candidates mc WHERE mc.mention_id=m.id AND mc.person_id=?
                AND credible_person_alias(?,m.matched_alias)))) AND (b.subject_person_id IS NULL OR b.subject_person_id!=?)"""
            args=[person_id,person_id,owner["canonical_name"],person_id]
            if status!="all":sql+=" AND m.identity_review_status=?";args.append(status)
            return enrich_mentions(db,_list(db,sql+" ORDER BY m.id",args,page,page_size))

    @app.get("/api/search")
    def search(q:str=Query("",max_length=300),scope:Literal["text","titles","people","topics"]="text",mode:Literal["words","phrase"]="words",page:int=Query(1,ge=1),page_size:int=Query(24,ge=1,le=100)):
        query=fts_query(q,mode=="phrase")
        if not query:return {"items":[],"total":0,"page":page,"page_size":page_size,"query":q}
        if scope=="people":
            result=people(q,page,page_size)
            result["items"]=[dict(row,heading=row["display_name"],text_original=row["canonical_name"],match_type="name_candidate") for row in result["items"]]
            return result
        if scope=="topics":
            result=topics(None,q,page,page_size)
            result["items"]=[dict(row,heading=row["name"],text_original=row["search_terms_csv"],match_type="dictionary_candidate",topic_id=row["id"]) for row in result["items"]]
            return result
        with session() as db:
            if scope=="titles":
                sql="SELECT b.id,b.id biography_id,b.section_id,b.source_id,b.heading,SUBSTR(b.full_text,1,400) text_original,b.source_char_start,MIN(b.source_char_end,b.source_char_start+400) source_char_end,b.source_char_end biography_char_end,(LENGTH(b.full_text)>400) preview_truncated,b.first_page_marker page_marker,'title_match' match_type,"+title_fields+" FROM biography_titles_fts f JOIN biographies b ON b.id=f.rowid LEFT JOIN biography_title_annotations t ON t.biography_id=b.id WHERE biography_titles_fts MATCH ? ORDER BY bm25(biography_titles_fts),b.id"
                result=_list(db,sql,(query,),page,page_size)
            else:
                phrase = " ".join(normalize_arabic(q).split()[:30]) if mode == "phrase" else None
                sql,args=text_query(query,phrase)
                result=_list(db,sql,args,page,page_size)
                narrow_bridges(result["items"],phrase)
            result["query"]=q
            return _witness_page_markers(db,result)

    @app.get("/api/reviews")
    def review_queue(kind:Literal["topics","mentions","segments"]="topics",status:Literal["all","candidate","reviewed","rejected"]="candidate",page:int=Query(1,ge=1),page_size:int=Query(24,ge=1,le=100)):
        with session() as db:
            if kind=="topics":sql=witness_cte(db)+evidence_sql;col="w.review_status"
            elif kind=="mentions":sql=mentions_sql;col="m.identity_review_status"
            else:sql="SELECT s.*,COALESCE(b.heading,sc.heading) heading FROM segments s LEFT JOIN biographies b ON b.id=s.biography_id JOIN source_sections sc ON sc.id=s.section_id";col="s.segmentation_status"
            args=[]
            if status!="all":sql+=" WHERE "+col+"=?";args.append(status)
            result=_list(db,sql+" ORDER BY 1",args,page,page_size)
            if kind=="mentions":
                return enrich_mentions(db,result)
            if kind=="topics":
                for row in result["items"]:
                    row["review_status"]=row.pop("effective_review_status")
            return _witness_page_markers(db,result)

    def log(db,kind,entity_id,before,after,reviewer,note):
        db.execute("INSERT INTO review_log(entity_type,entity_id,change_summary,reviewer) VALUES (?,?,?,?)",(kind,entity_id,json.dumps({"before":before,"after":after,"note":note},ensure_ascii=False),reviewer_name(reviewer)))

    @app.get("/api/people/{person_id}/identity-links")
    def person_identity_links(person_id: int):
        with session() as db:
            _one(db, "SELECT id FROM people WHERE id=?", (person_id,))
            rows = db.execute("""
                SELECT l.id,p.id person_id,p.source_id,p.canonical_name,l.biography_id,
                       l.source_char_start,l.source_char_end,l.evidence_text
                  FROM person_identity_links l
                  JOIN people p ON p.id=CASE WHEN l.first_person_id=? THEN l.second_person_id ELSE l.first_person_id END
                 WHERE (l.first_person_id=? OR l.second_person_id=?) AND l.review_status='reviewed'
                 ORDER BY l.id
            """, (person_id, person_id, person_id))
            return {"items": [dict(row, display_name=display_name(row["canonical_name"])) for row in rows]}

    @app.post("/api/people/{person_id}/identity-links")
    def review_identity_link(person_id: int, payload: IdentityLinkReview):
        other = payload.other_person_id
        if person_id == other or not payload.note.strip() or not reviewer_name(payload.reviewer).strip():
            raise HTTPException(422, "اختر هويتين مختلفتين واذكر اسم المراجع وسبب القرار.")
        first, second = sorted((person_id, other))
        with session() as db:
            db.execute("BEGIN IMMEDIATE")
            one = _one(db, "SELECT source_id FROM people WHERE id=?", (first,))
            two = _one(db, "SELECT source_id FROM people WHERE id=?", (second,))
            if one["source_id"] != two["source_id"]:
                raise HTTPException(422, "اختر هويتين من المصدر نفسه.")
            row = db.execute("SELECT * FROM person_identity_links WHERE first_person_id=? AND second_person_id=?",
                             (first, second)).fetchone()
            before = dict(row) if row else None
            if payload.review_status == "retracted":
                if not before or before["review_status"] != "reviewed":
                    raise HTTPException(409, "لا يوجد ربط معتمد للتراجع عنه.")
                identifier = before["id"]
                db.execute("UPDATE person_identity_links SET review_status='retracted' WHERE id=?", (identifier,))
            else:
                if payload.biography_id is None or payload.source_char_start is None or payload.source_char_end is None:
                    raise HTTPException(422, "حدد ترجمة الشاهد ونطاقه.")
                bio = _one(db, "SELECT source_id,source_char_start,source_char_end,full_text FROM biographies WHERE id=?", (payload.biography_id,))
                a, b = payload.source_char_start, payload.source_char_end
                offset = bio["source_char_start"]
                if bio["source_id"] != one["source_id"] or not offset <= a < b <= bio["source_char_end"] or b-a > 2000:
                    raise HTTPException(422, "يجب أن يقع الشاهد داخل ترجمة من المصدر نفسه وأن يقتصر على ٢٠٠٠ محرف.")
                literal = bio["full_text"][a-offset:b-offset]
                identifier = db.execute("""
                    INSERT INTO person_identity_links(first_person_id,second_person_id,biography_id,
                        source_char_start,source_char_end,evidence_text,review_status)
                    VALUES (?,?,?,?,?,?,'reviewed')
                    ON CONFLICT(first_person_id,second_person_id) DO UPDATE SET biography_id=excluded.biography_id,
                        source_char_start=excluded.source_char_start,source_char_end=excluded.source_char_end,
                        evidence_text=excluded.evidence_text,review_status='reviewed' RETURNING id
                """, (first, second, payload.biography_id, a, b, literal)).fetchone()[0]
            after = _one(db, "SELECT * FROM person_identity_links WHERE id=?", (identifier,))
            log(db, "person_identity_link", identifier, before, after, payload.reviewer, payload.note.strip())
            return after

    @app.post("/api/people/{person_id}/aliases")
    def review_person_alias(person_id: int, payload: AliasReview):
        alias_text = payload.alias.strip()
        normalized = normalize_arabic(alias_text)
        note = payload.note.strip()
        if not alias_text or not normalized or not note or not reviewer_name(payload.reviewer).strip():
            raise HTTPException(422, "أدخل الصيغة والسبب واسم المراجع.")
        if (payload.source_char_start is None) != (payload.source_char_end is None):
            raise HTTPException(422, "حدّد بداية الشاهد ونهايته معًا.")
        with session() as db:
            db.execute("BEGIN IMMEDIATE")
            person = _one(db, "SELECT * FROM people WHERE id=?", (person_id,))
            existing = db.execute(
                "SELECT * FROM person_aliases WHERE person_id=? AND normalized_alias=?",
                (person_id, normalized),
            ).fetchone()
            before = dict(existing) if existing else None
            if payload.review_status == "rejected" and before is None:
                raise HTTPException(404, "الصيغة غير موجودة للتراجع عنها.")
            bio_id = payload.evidence_biography_id if payload.evidence_biography_id is not None else (before["evidence_biography_id"] if before else None)
            if before is None and bio_id is None:
                raise HTTPException(422, "حدّد ترجمة الشاهد لهذه الصيغة.")
            evidence_text = None
            if bio_id is not None:
                bio = _one(db, "SELECT id,source_id,source_char_start,source_char_end,full_text FROM biographies WHERE id=?", (bio_id,))
                if bio["source_id"] != person["source_id"]:
                    raise HTTPException(422, "يجب أن تقع ترجمة الشاهد في المصدر نفسه.")
                if payload.source_char_start is not None:
                    a, b = payload.source_char_start, payload.source_char_end
                    offset = bio["source_char_start"]
                    if not offset <= a < b <= bio["source_char_end"] or b - a > 2000:
                        raise HTTPException(422, "يجب أن يقع الشاهد داخل الترجمة وألا يتجاوز ٢٠٠٠ محرف.")
                    evidence_text = bio["full_text"][a - offset:b - offset]
            elif payload.source_char_start is not None:
                raise HTTPException(422, "حدّد ترجمة الشاهد مع نطاقه.")
            if before:
                db.execute(
                    "UPDATE person_aliases SET alias=?,evidence_biography_id=?,review_status=? WHERE id=?",
                    (alias_text, bio_id, payload.review_status, before["id"]),
                )
                alias_id = before["id"]
            else:
                alias_id = db.execute(
                    "INSERT INTO person_aliases(person_id,alias,normalized_alias,evidence_biography_id,review_status) VALUES (?,?,?,?,?)",
                    (person_id, alias_text, normalized, bio_id, payload.review_status),
                ).lastrowid
            after = _one(
                db,
                """SELECT a.*,b.heading evidence_biography_heading,b.source_ordinal evidence_biography_ordinal
                     FROM person_aliases a LEFT JOIN biographies b ON b.id=a.evidence_biography_id
                    WHERE a.id=?""",
                (alias_id,),
            )
            if evidence_text is not None:
                after["evidence_text"] = evidence_text
                after["source_char_start"] = payload.source_char_start
                after["source_char_end"] = payload.source_char_end
            log(db, "person_alias", alias_id, before, after, payload.reviewer, note)
            return after

    @app.post("/api/reviews/topic-hits/{hit_id}")
    def review_topic(hit_id:int,payload:Review):
        with session() as db:
            db.execute("BEGIN IMMEDIATE")
            before=_one(db,"SELECT * FROM topic_hits WHERE id=?",(hit_id,))
            segment=_one(db,"SELECT * FROM segments WHERE id=?",(before["segment_id"],))
            a=payload.source_char_start if payload.source_char_start is not None else before["source_char_start"]
            b=payload.source_char_end if payload.source_char_end is not None else before["source_char_end"]
            if not segment["source_char_start"]<=a<b<=segment["source_char_end"]:
                raise HTTPException(422,"حدود الشاهد يجب أن تقع داخل المقطع الأصلي")
            topic_id=payload.topic_id if payload.topic_id is not None else before["topic_id"]
            _one(db,"SELECT id FROM topics WHERE id=? AND parent_id IS NOT NULL",(topic_id,))
            literal=segment["text_original"][a-segment["source_char_start"]:b-segment["source_char_start"]]
            try:
                db.execute("UPDATE topic_hits SET topic_id=?,source_char_start=?,source_char_end=?,evidence_text=?,review_status=?,reviewer_note=? WHERE id=?",(topic_id,a,b,literal,payload.review_status,payload.note,hit_id))
            except sqlite3.IntegrityError:
                raise HTTPException(409,"يوجد وسم بهذا الموضوع لهذا المقطع؛ راجع الوسم الموجود")
            after=_one(db,"SELECT * FROM topic_hits WHERE id=?",(hit_id,))
            log(db,"topic_hit",hit_id,before,after,payload.reviewer,payload.note)
            return after

    @app.post("/api/segments/{segment_id}/topic-hits")
    def manual_topic_hit(segment_id:int,payload:ManualTopicHit):
        with session() as db:
            db.execute("BEGIN IMMEDIATE")
            segment=_one(db,"SELECT * FROM segments WHERE id=?",(segment_id,))
            _one(db,"SELECT id FROM topics WHERE id=? AND parent_id IS NOT NULL",(payload.topic_id,))
            a,b=payload.source_char_start,payload.source_char_end
            if not segment["source_char_start"]<=a<b<=segment["source_char_end"]:
                raise HTTPException(422,"الشاهد اليدوي يجب أن يقع داخل المقطع الأصلي")
            literal=segment["text_original"][a-segment["source_char_start"]:b-segment["source_char_start"]]
            try:
                hit_id=db.execute("INSERT INTO topic_hits(topic_id,segment_id,evidence_text,source_char_start,source_char_end,matched_phrase,method,review_status,reviewer_note) VALUES (?,?,?,?,?,?,?,?,?)",(payload.topic_id,segment_id,literal,a,b,literal,"manual",payload.review_status,payload.note)).lastrowid
            except sqlite3.IntegrityError:
                raise HTTPException(409,"يوجد وسم لهذا الموضوع والمقطع؛ عدّل الوسم الموجود")
            after=_one(db,"SELECT * FROM topic_hits WHERE id=?",(hit_id,))
            log(db,"topic_hit",hit_id,None,after,payload.reviewer,payload.note)
            return after

    @app.post("/api/reviews/mentions/{mention_id}")
    def review_mention(mention_id:int,payload:Review):
        with session() as db:
            db.execute("BEGIN IMMEDIATE")
            before=_one(db,"SELECT * FROM person_mentions WHERE id=?",(mention_id,))
            person_id=payload.person_id if "person_id" in payload.model_fields_set else before["person_id"]
            if payload.review_status=="reviewed" and not person_id:
                raise HTTPException(422,"اختر هوية العلم قبل اعتماد المطابقة")
            if person_id:
                person=_one(db,"SELECT * FROM people WHERE id=?",(person_id,))
                if person["source_id"]!=before["source_id"]:
                    raise HTTPException(422,"الهوية من مصدر آخر؛ يلزم ربط مصادر محقق")
                owner=db.execute("SELECT subject_person_id FROM biographies WHERE id=?",(before["biography_id"],)).fetchone()
                if owner and owner[0]==person_id:raise HTTPException(422,"هذا صاحب الترجمة؛ ليس موضع ذكر في ترجمة غيره")
            segment=_one(db,"SELECT * FROM segments WHERE id=?",(before["segment_id"],))
            a=payload.source_char_start if payload.source_char_start is not None else before["source_char_start"]
            b=payload.source_char_end if payload.source_char_end is not None else before["source_char_end"]
            if not segment["source_char_start"]<=a<b<=segment["source_char_end"]:
                raise HTTPException(422,"حدود ذكر العلم يجب أن تقع داخل المقطع الأصلي")
            literal=segment["text_original"][a-segment["source_char_start"]:b-segment["source_char_start"]]
            db.execute("UPDATE person_mentions SET person_id=?,identity_review_status=?,reviewer_note=?,source_char_start=?,source_char_end=?,mention_literal=?,evidence_text=? WHERE id=?",(person_id,payload.review_status,payload.note,a,b,literal,literal,mention_id))
            after=_one(db,"SELECT * FROM person_mentions WHERE id=?",(mention_id,))
            log(db,"person_mention",mention_id,before,after,payload.reviewer,payload.note)
            return after

    @app.post("/api/reviews/segments/{segment_id}")
    def review_segment(segment_id:int,payload:SegmentReview):
        with session() as db:
            db.execute("BEGIN IMMEDIATE")
            before=_one(db,"SELECT * FROM segments WHERE id=?",(segment_id,))
            section=_one(db,"SELECT * FROM source_sections WHERE id=?",(before["section_id"],))
            a,b=payload.source_char_start,payload.source_char_end
            if not section["source_char_start"]<=a<b<=section["source_char_end"]:
                raise HTTPException(422,"حدود المقطع يجب أن تبقى داخل قسم المصدر الأصلي")
            outside=db.execute("SELECT COUNT(*) FROM topic_hits WHERE segment_id=? AND (source_char_start<? OR source_char_end>?)",(segment_id,a,b)).fetchone()[0]+db.execute("SELECT COUNT(*) FROM person_mentions WHERE segment_id=? AND (source_char_start<? OR source_char_end>?)",(segment_id,a,b)).fetchone()[0]
            if outside or pilot_evidence_outside(db,segment_id,a,b):
                raise HTTPException(409,"الحدود تستبعد شواهد مرتبطة؛ وسّع الحدود أو راجع الشواهد أولًا")
            literal=section["full_text"][a-section["source_char_start"]:b-section["source_char_start"]]
            normalized=normalize_arabic(literal)
            marker=db.execute("SELECT raw_marker FROM page_markers WHERE source_id=? AND source_char_offset>=? ORDER BY source_char_offset LIMIT 1",(before["source_id"],a)).fetchone()
            page_marker=marker[0] if marker and marker[0]!="PageV00P000" else None
            db.execute("UPDATE segments SET source_char_start=?,source_char_end=?,text_original=?,normalized_search_text=?,segment_type=?,segmentation_status='reviewed',page_marker=? WHERE id=?",(a,b,literal,normalized,payload.segment_type,page_marker,segment_id))
            db.execute("DELETE FROM segments_fts WHERE segment_id=?",(segment_id,))
            db.execute("INSERT INTO segments_fts(segment_id,normalized_search_text) VALUES (?,?)",(segment_id,normalized))
            update_segment(db,segment_id)
            after=_one(db,"SELECT * FROM segments WHERE id=?",(segment_id,))
            log(db,"segment",segment_id,before,after,payload.reviewer,payload.note)
            return after

    @app.get("/api/review-log")
    def review_log(page:int=Query(1,ge=1),page_size:int=Query(24,ge=1,le=100)):
        with session() as db:return _list(db,"SELECT * FROM review_log ORDER BY id DESC",page=page,page_size=page_size)

    return app

app = create_app()
