"""The pilot mutates only isolated, explicitly synthetic fixtures in API tests."""
import copy
import hashlib
import json
import sqlite3

import pytest

from backend.db import connect
from backend.pilot import prepare, presentation, search_scope, validate_document, topic_candidates


@pytest.fixture
def pilot_book(book):
    documents=[]
    with connect(book['database']) as db:
        sha=db.execute('SELECT sha256 FROM sources').fetchone()[0]
        for bio in db.execute('SELECT * FROM biographies ORDER BY id'):
            segments=[]
            for segment in db.execute('SELECT * FROM segments WHERE biography_id=?',(bio['id'],)):
                topics=[]
                if bio['id']==1 and not segments:
                    topics=[{'topic':'موضوع اصطناعي خارج المعجم','category':'القلب والسلوك','aliases':['معنى اختباري'],'rationale':'عينة اصطناعية لقياس الربط الحرفي فقط','relation_type':'discussion','subject_scope':'general_context','stance':'reported','evidence_start':segment['source_char_start'],'evidence_end':segment['source_char_end'],'context_start':segment['source_char_start'],'context_end':segment['source_char_end']}]
                old=[{'hit_id':hit[0],'decision':'exclude','reason':'توصية اختبارية صريحة لا اعتماد بشري'} for hit in db.execute('SELECT id FROM topic_hits WHERE segment_id=?',(segment['id'],))]
                segments.append({'segment_id':segment['id'],'assessment':'supported' if topics else 'no_clear_topic','note':'قرأ هذا المقطع الاصطناعي لغرض الاختبار','topics':topics,'existing_hits':old})
            documents.append({'source_sha256':sha,'biography_id':bio['id'],'source_char_start':bio['source_char_start'],'source_char_end':bio['source_char_end'],'reviewer':'وكيل اختبار','segments':segments,'presentation':{key:[] for key in ('headings','quotes','poetry','lists','bold','keywords','names','footnotes')},'gold':[]})
    return {**book,'documents':documents}


def test_prepare_backup_idempotency_and_no_automatic_human_approval(pilot_book):
    p=pilot_book
    with connect(p['database']) as db:
        before={table:[tuple(r) for r in db.execute('SELECT * FROM '+table+' ORDER BY id')] for table in ('sources','biographies','segments','topic_hits','review_log','person_mentions')}
    result=prepare(p['database'],p['documents'])
    assert result['status']=='ready'
    assert __import__('pathlib').Path(result['backup']).is_file()
    assert prepare(p['database'],p['documents'])['status']=='unchanged'
    with connect(p['database']) as db:
        assert all(before[t]==[tuple(r) for r in db.execute('SELECT * FROM '+t+' ORDER BY id')] for t in before)
        assert db.execute("SELECT COUNT(*) FROM pilot_evidence WHERE human_status!='pending'").fetchone()[0]==0
        assert db.execute('SELECT COUNT(*) FROM pilot_coverage').fetchone()[0]==sum(len(d['segments']) for d in p['documents'])
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
    rows=topic_candidates(p['database'],'"معني اختباري"',{})
    assert rows and all(r['agent_decision']=='supported' for r in rows)
    assert topic_candidates(p['database'],'"معني اختباري"',{'reviewed_only':True})==[]


def test_validation_rejects_changed_source_missing_coverage_foreign_hits_and_crossing_spans(pilot_book):
    p=pilot_book
    with connect(p['database']) as db:
        original=p['documents'][0]
        validate_document(db,original)
        bad=copy.deepcopy(original);bad['source_sha256']='0'*64
        with pytest.raises(ValueError):validate_document(db,bad)
        bad=copy.deepcopy(original);bad['segments'].pop()
        with pytest.raises(ValueError):validate_document(db,bad)
        bad=copy.deepcopy(original);bad['segments'][0]['topics'][0]['evidence_end']=original['source_char_end']+1
        with pytest.raises(ValueError):validate_document(db,bad)
        bad=copy.deepcopy(original);bad['segments'][0]['existing_hits'].append({'hit_id':999999,'decision':'keep','reason':'invalid'})
        with pytest.raises(ValueError):validate_document(db,bad)
        bad=copy.deepcopy(original);bad['presentation']['footnotes']=[{'start':original['source_char_start'],'end':original['source_char_start']+3}]
        with pytest.raises(ValueError):validate_document(db,bad)


def test_presentation_scope_and_stale_source_fails_closed(pilot_book):
    p=pilot_book
    prepare(p['database'],p['documents'])
    view=presentation(p['database'],1)
    assert view['available'] and view['reading_view']['coverage']['complete']
    assert view['source_sha256']==p['documents'][0]['source_sha256']
    assert '🧪' in view['plain_text']
    with connect(p['database']) as db:
        db.execute("UPDATE sources SET sha256=?",('f'*64,))
    assert presentation(p['database'],1)['status']=='stale'
    assert topic_candidates(p['database'],'"معني اختباري"',{})==[]


def test_human_review_transaction_and_search_cache_invalidation(pilot_book,monkeypatch):
    from backend.app import create_app
    from backend import smart_search
    from fastapi.testclient import TestClient
    monkeypatch.setenv('SIYAR_SEMANTIC_DISABLED','1')
    p=pilot_book;prepare(p['database'],p['documents'])
    smart_search._CACHE.clear()
    plan={'meaning':'معنى اختباري','pilot_only':True,'topic_mode':'boost','reviewed_only':False}
    first=smart_search.smart_search({'q':'معنى اختباري','plan':plan},p['database'])
    assert first['ranking']['topic_candidates']>=1
    assert any(i['match_type']=='topic_candidate' for i in first['items'])
    filtered=smart_search.smart_search({'q':'معنى اختباري','plan':{**plan,'reviewed_only':True}},p['database'])
    assert filtered['total']==0
    with TestClient(create_app(p['database'],p['source'])) as client:
        queue=client.get('/api/pilot/reviews').json()
        item=next(x for x in queue['items'] if x['agent_decision']=='supported')
        assert client.get('/api/biographies/1/topics').json()['coverage']['human_checked']==0
        bad=client.post(f"/api/pilot/reviews/{item['id']}",json={'decision':'reviewed','reviewer':'إنسان اختباري','source_char_end':999999})
        assert bad.status_code==422
        approved=client.post(f"/api/pilot/reviews/{item['id']}",json={'decision':'reviewed','reviewer':'إنسان اختباري','note':'اعتماد ضمن قاعدة اصطناعية فقط'})
        assert approved.status_code==200
        assert approved.json()['human_status']=='reviewed'
        assert client.post(f"/api/pilot/reviews/{item['id']}",json={'decision':'rejected','reviewer':'إنسان'}).status_code==409
        assert client.post(f"/api/pilot/reviews/{item['id']}",json={'decision':'reviewed','reviewer':'إنسان'},headers={'origin':'https://evil.invalid'}).status_code==403
    assert smart_search.smart_search({'q':'معنى اختباري','plan':plan},p['database'])['cache_hit'] is False
    positive=smart_search.smart_search({'q':'معنى اختباري','plan':{**plan,'reviewed_only':True}},p['database'])
    assert positive['items']
    with connect(p['database']) as db:
        assert db.execute("SELECT COUNT(*) FROM topic_hits WHERE review_status='reviewed'").fetchone()[0]==1
        assert db.execute('SELECT COUNT(*) FROM pilot_events').fetchone()[0]==1
    changed=copy.deepcopy(p['documents']);changed[0]['segments'][0]['note']+=' تغيير'
    with pytest.raises(ValueError,match='قرارات بشرية'):prepare(p['database'],changed)


def test_approved_exclusion_never_enters_topic_channel(pilot_book,monkeypatch):
    from backend.app import create_app
    from fastapi.testclient import TestClient
    monkeypatch.setenv('SIYAR_SEMANTIC_DISABLED','1')
    p=pilot_book;prepare(p['database'],p['documents'])
    with TestClient(create_app(p['database'],p['source'])) as client:
        queue=client.get('/api/pilot/reviews?page_size=100').json()['items']
        item=next(x for x in queue if x['agent_decision']=='exclude')
        response=client.post(f"/api/pilot/reviews/{item['id']}",json={'decision':'reviewed','reviewer':'إنسان اختباري'})
        assert response.status_code==200
    with connect(p['database']) as db:
        assert db.execute('SELECT review_status FROM topic_hits WHERE id=?',(item['original_hit_id'],)).fetchone()[0]=='rejected'
    assert all(row['id']!=item['id'] for row in topic_candidates(p['database'],'',{'topic_ids':[item['topic_id']]}))


def test_explicit_topic_filter_and_empty_selection_are_not_silent_boost(pilot_book,monkeypatch):
    from backend import smart_search
    monkeypatch.setenv('SIYAR_SEMANTIC_DISABLED','1')
    p=pilot_book;prepare(p['database'],p['documents']);smart_search._CACHE.clear()
    with connect(p['database']) as db:
        topic=db.execute("SELECT id FROM topics WHERE name='موضوع اصطناعي خارج المعجم'").fetchone()[0]
    result=smart_search.smart_search({'q':'معنى اختباري','plan':{'topic_ids':[topic],'topic_mode':'filter','pilot_only':True}},p['database'])
    assert result['items'] and all(i['biography_id']==1 for i in result['items'])
    empty=smart_search.smart_search({'q':'الإخلاص','plan':{'topic_mode':'filter'}},p['database'])
    assert empty['total']==0


def test_human_coverage_is_separate_from_topic_approval(pilot_book,monkeypatch):
    from backend.app import create_app
    from fastapi.testclient import TestClient
    monkeypatch.setenv('SIYAR_SEMANTIC_DISABLED','1')
    p=pilot_book;prepare(p['database'],p['documents'])
    with TestClient(create_app(p['database'],p['source'])) as client:
        rows=client.get('/api/pilot/coverage?biography_id=1').json()
        item=next(r for r in rows['items'] if r['assessment']=='no_clear_topic')
        response=client.post(f"/api/pilot/coverage/{item['segment_id']}",json={'reviewer':'إنسان اختباري','note':'قراءة الفقرة فقط؛ دون اعتماد أي وسم'})
        assert response.status_code==200
        assert client.get('/api/biographies/1/topics').json()['coverage']['human_checked']==1
        assert client.get('/api/pilot/coverage?status=reviewed').json()['total']==1
        assert client.post(f"/api/pilot/coverage/{item['segment_id']}",json={'reviewer':'آخر'}).status_code==409
    with connect(p['database']) as db:
        assert db.execute("SELECT COUNT(*) FROM topic_hits WHERE review_status='reviewed'").fetchone()[0]==0
        assert db.execute("SELECT actor_kind FROM pilot_events").fetchone()[0]=='human'


def test_human_approval_log_keeps_canonical_rows_before_and_after(pilot_book,monkeypatch):
    from backend.app import create_app
    from fastapi.testclient import TestClient
    monkeypatch.setenv('SIYAR_SEMANTIC_DISABLED','1')
    p=pilot_book;prepare(p['database'],p['documents'])
    with TestClient(create_app(p['database'],p['source'])) as client:
        item=next(r for r in client.get('/api/pilot/reviews').json()['items'] if r['agent_decision']=='supported')
        assert client.post(f"/api/pilot/reviews/{item['id']}",json={'decision':'reviewed','reviewer':'إنسان اختباري'}).status_code==200
    with connect(p['database']) as db:
        change=json.loads(db.execute("SELECT change_summary FROM review_log WHERE entity_type='pilot_topic'").fetchone()[0])
        assert 'canonical_before' in change['after']
        after=change['after']['canonical_after']
        assert after and any(r['review_status']=='reviewed' for r in after)
        assert all(r['evidence_text']==p['text'][r['source_char_start']:r['source_char_end']] for r in after)


def test_generic_rejection_overrides_pilot_approval_across_public_views(pilot_book):
    from backend.app import create_app
    from fastapi.testclient import TestClient

    p = pilot_book
    segment = p["documents"][0]["segments"][0]
    segment["topics"].append(copy.deepcopy(segment["topics"][0]))
    prepare(p["database"], p["documents"])
    with TestClient(create_app(p["database"], p["source"])) as client:
        proposal = next(row for row in client.get("/api/pilot/reviews").json()["items"]
                        if row["agent_decision"] == "supported")
        evidence_url = f"/api/topics/{proposal['topic_id']}/evidence"
        pilot_url = f"/api/pilot/evidence?topic_id={proposal['topic_id']}&status=reviewed"
        review_url = f"/api/pilot/reviews/{proposal['id']}"
        decision = {"decision": "reviewed", "reviewer": "مراجع اصطناعي",
                    "source_char_start": proposal["source_char_start"] + 2}
        approval = client.post(review_url, json=decision)
        assert approval.status_code == 200
        hits = client.get(evidence_url, params={"status": "reviewed"}).json()
        assert hits["total"] == 1
        assert client.get(evidence_url).json()["total"] == 1
        witness = hits["items"][0]
        assert witness["pilot_evidence_id"] == proposal["id"]
        assert witness["id"] == witness["hit_id"] > 0
        assert witness["evidence_text"] == p["text"][witness["source_char_start"]:witness["source_char_end"]]
        assert witness["text_original"] == p["text"][witness["context_char_start"]:witness["context_char_end"]]
        assert client.get(pilot_url).json()["total"] == 1
        assert client.get("/api/stats").json()["reviewed_topics"] == 1
        plan = {"topic_mode": "filter", "topic_ids": [proposal["topic_id"]], "reviewed_only": True}
        assert len(search_scope(p["database"], plan)[1]) == 1

        # A generic reviewer can revise the literal range. The historical
        # proposal stays in the audit trail but its rationale no longer decorates the edited witness.
        generic_review = f"/api/reviews/topic-hits/{witness['hit_id']}"
        changed = client.post(generic_review, json={"review_status": "reviewed", "reviewer": "مراجع ثانٍ",
                                                    "source_char_start": proposal["source_char_start"] + 3})
        assert changed.status_code == 200
        edited = client.get(evidence_url, params={"status": "reviewed"}).json()["items"]
        assert len(edited) == 1 and edited[0]["origin"] == "canonical"
        assert client.get(evidence_url).json()["total"] == 1
        assert client.post(generic_review, json={"review_status": "rejected", "reviewer": "مراجع ثانٍ"}).status_code == 200
        assert client.get(evidence_url, params={"status": "reviewed"}).json()["total"] == 0
        assert client.get(evidence_url, params={"status": "rejected"}).json()["total"] == 1
        assert client.get(pilot_url).json()["total"] == 0
        assert client.get("/api/stats").json()["reviewed_topics"] == 0
        assert search_scope(p["database"], plan)[1] == []
        assert all(group["topic_id"] != proposal["topic_id"] for group in
                   client.get(f"/api/biographies/{proposal['biography_id']}/topics").json()["items"])
        audit = client.get("/api/pilot/reviews", params={"status": "rejected", "topic_id": proposal["topic_id"]}).json()
        assert audit["items"][0]["human_decision"] == "reviewed"
        assert audit["items"][0]["human_status"] == "rejected"
    with connect(p["database"]) as db:
        assert db.execute("SELECT human_status FROM pilot_evidence WHERE id=?", (proposal["id"],)).fetchone()[0] == "reviewed"
        assert db.execute("SELECT COUNT(*) FROM pilot_events WHERE evidence_id=?", (proposal["id"],)).fetchone()[0] == 1


def test_segment_review_preserves_pending_pilot_witness(pilot_book):
    from backend.app import create_app
    from fastapi.testclient import TestClient

    p = pilot_book
    prepare(p["database"], p["documents"])
    with TestClient(create_app(p["database"], p["source"])) as client:
        proposal = next(item for item in client.get("/api/pilot/reviews").json()["items"]
                        if item["agent_decision"] == "supported")
        response = client.post(f"/api/reviews/segments/{proposal['segment_id']}", json={
            "source_char_start": proposal["source_char_start"] + 1,
            "source_char_end": proposal["source_char_end"],
        })
        assert response.status_code == 409
        assert client.post(f"/api/pilot/reviews/{proposal['id']}", json={
            "decision": "reviewed", "reviewer": "مراجع اصطناعي",
        }).status_code == 200


def test_exact_legacy_pilot_rejection_yields_to_later_generic_reset(pilot_book):
    from backend.app import create_app
    from fastapi.testclient import TestClient

    p = pilot_book
    prepare(p["database"], p["documents"])
    with connect(p["database"]) as db:
        hit = db.execute("SELECT * FROM topic_hits ORDER BY id LIMIT 1").fetchone()
        # Reproduce a stored decision from before canonical rejection was synchronized.
        db.execute("""UPDATE pilot_evidence SET agent_decision='supported',human_status='rejected'
                      WHERE original_hit_id=?""", (hit["id"],))
    evidence_url = f"/api/topics/{hit['topic_id']}/evidence"
    with TestClient(create_app(p["database"], p["source"])) as client:
        assert any(item["id"] == hit["id"] for item in
                   client.get(evidence_url, params={"status": "rejected"}).json()["items"])
        reset = client.post(f"/api/reviews/topic-hits/{hit['id']}", json={
            "review_status": "candidate", "reviewer": "مراجع اصطناعي",
        })
        assert reset.status_code == 200
        assert any(item["id"] == hit["id"] for item in
                   client.get(evidence_url, params={"status": "candidate"}).json()["items"])


def test_uncurated_biography_topics_paginate_literal_canonical_witnesses(client):
    topics = client.get("/api/biographies/2/topics", params={"page_size": 1}).json()
    assert topics["pilot"] is False
    assert topics["coverage"]["agent_checked"] == 0
    assert topics["total"] >= 2
    assert sum(len(group["evidence"]) for group in topics["items"]) == 1
    first = topics["items"][0]["evidence"][0]
    assert first["origin"] == "canonical" and first["method"] == "keyword_candidate"
    assert first["agent_decision"] is None and first["review_status"] == "candidate"
    assert first["source_sha256"] and first["source_ordinal"] == 2
    assert first["page_reference_status"] == "raw_unverified"
    assert "first_page_marker" in first and first["reading_view"]["blocks"]
    second = client.get("/api/biographies/2/topics", params={"page_size": 1, "page": 2}).json()
    assert second["items"][0]["evidence"][0]["id"] != first["id"]


def test_duplicate_pilot_witness_shares_rejection_without_losing_proposals(pilot_book):
    from backend.app import create_app
    from fastapi.testclient import TestClient

    p = pilot_book
    segment = p["documents"][0]["segments"][0]
    segment["topics"].append(copy.deepcopy(segment["topics"][0]))
    prepare(p["database"], p["documents"])
    with TestClient(create_app(p["database"], p["source"])) as client:
        items = [item for item in client.get("/api/pilot/reviews", params={"page_size": 100}).json()["items"]
                 if item["segment_id"] == segment["segment_id"] and item["agent_decision"] == "supported"]
        assert len(items) == 2
        topic_id = items[0]["topic_id"]
        public = "/api/pilot/evidence"
        pending_count = client.get(public, params={"topic_id": topic_id}).json()["total"]
        assert client.post(f"/api/pilot/reviews/{items[0]['id']}", json={
            "decision": "rejected", "reviewer": "مراجع اصطناعي",
        }).status_code == 200
        assert client.get(public, params={"topic_id": topic_id}).json()["total"] == pending_count - 1
        assert client.post(f"/api/pilot/reviews/{items[1]['id']}", json={
            "decision": "reviewed", "reviewer": "مراجع اصطناعي",
        }).status_code == 409
    with connect(p["database"]) as db:
        assert db.execute("SELECT COUNT(*) FROM pilot_evidence WHERE id IN (?,?)",
                          (items[0]["id"], items[1]["id"])).fetchone()[0] == 2
