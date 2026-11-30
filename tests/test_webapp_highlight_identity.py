"""Repeated clicks, retries, concurrent jobs and reimports preserve card identity."""
import json
import sqlite3
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest

from articles_to_anki.cards import llm_cache
from articles_to_anki.cards.enrichment import enrich_highlight_row
from articles_to_anki.documents import processing
from articles_to_anki.documents.highlight_store import store_highlight
from articles_to_anki.extract import ExtractedHighlight
from articles_to_anki.webapp import make_target_context
from support_webapp import csrf, identify, install_fake_enrichment, make_app, pdf_bytes


SENTENCE = "This is a robust result."


def upload(client, token, name):
    client.post("/upload/pdf", data={"csrf_token": token, "file": (pdf_bytes(), name)},
                content_type="multipart/form-data")


def mark(client, document, offset, sentence=SENTENCE):
    url = f"/api/article/{document}/highlights"
    response = client.post(url, json={
        "id": str(uuid.uuid4()), "page": 1, "target": "robust", "sentence": sentence,
        "rects": [{"x1": 80 + offset, "y1": 190, "x2": 120 + offset, "y2": 205}],
    }, headers={"X-CSRF-Token": csrf(client.get(f"/article/{document}"))})
    assert response.status_code == 200
    return response.get_json()["highlight"]["id"]


def test_reader_uses_imported_mark_with_shifted_bounds_and_reimport_keeps_links(tmp_path, monkeypatch):
    install_fake_enrichment(monkeypatch)
    extracted = ExtractedHighlight(make_target_context("robust", SENTENCE, page=1),
                                  [{"x1": 80, "y1": 190, "x2": 120, "y2": 205}])
    monkeypatch.setattr(processing, "extract_highlights", lambda *a, **kw: [extracted])
    app = make_app(tmp_path, AUTO_PROCESS_UPLOADS=True)
    client = app.test_client()
    upload(client, csrf(identify(client)), "marked.pdf")
    with sqlite3.connect(app.config["DATABASE"]) as db:
        document, uid = db.execute("SELECT id, user_id FROM documents").fetchone()
        link = db.execute("SELECT card_id, highlight_id FROM card_highlights").fetchone()
        assert db.execute("SELECT card_id FROM card_review_queue").fetchall() == [(link[0],)]
        db.execute("DELETE FROM card_review_queue")
    assert mark(client, document, 2) == link[1]
    processing.process_document_highlights(app, document, uid)
    with sqlite3.connect(app.config["DATABASE"]) as db:
        assert db.execute("SELECT card_id, highlight_id FROM card_highlights").fetchall() == [link]
        assert db.execute("SELECT id FROM cards").fetchall() == [(link[0],)]
        assert db.execute("SELECT COUNT(*) FROM card_review_queue").fetchone()[0] == 0


@pytest.mark.parametrize("legacy", [False, True])
def test_repeated_context_in_another_document_reuses_card_after_deletion(tmp_path, monkeypatch, legacy):
    install_fake_enrichment(monkeypatch)
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf(identify(client))
    for name in ("one.pdf", "two.pdf"):
        upload(client, token, name)
    with sqlite3.connect(app.config["DATABASE"]) as db:
        first, second = [r[0] for r in db.execute("SELECT id FROM documents ORDER BY name")]
    a = mark(client, first, 0)
    if legacy:
        with sqlite3.connect(app.config["DATABASE"]) as db:
            db.execute("UPDATE cards SET semantic_version=0, contexts_json=NULL")
    monkeypatch.delenv("OPENROUTER_API_KEY")
    b = mark(client, second, 0)
    assert b != a
    with sqlite3.connect(app.config["DATABASE"]) as db:
        assert db.execute("SELECT COUNT(DISTINCT card_id), COUNT(*) FROM card_highlights").fetchone() == (1, 2)
    url = f"/api/article/{first}/highlights/{a}"
    assert client.delete(url, headers={"X-CSRF-Token": csrf(client.get(f"/article/{first}"))}).status_code == 200
    with sqlite3.connect(app.config["DATABASE"]) as db:
        card = db.execute("SELECT document_id, contexts_json FROM cards").fetchone()
        assert card[0] == second
        if not legacy:
            assert [item["id"] for item in json.loads(card[1]) if item["source"] == "user_pdf"] == [b]


def test_concurrent_new_contexts_reconsider_newly_created_sense(tmp_path, monkeypatch):
    install_fake_enrichment(monkeypatch)
    app = make_app(tmp_path)
    client = app.test_client()
    upload(client, csrf(identify(client)), "concurrent.pdf")
    with sqlite3.connect(app.config["DATABASE"]) as db:
        db.row_factory = sqlite3.Row
        document, uid = db.execute("SELECT id, user_id FROM documents").fetchone()
        ids = []
        for i, sentence in enumerate((SENTENCE, "It needs a robust implementation.")):
            row = store_highlight(
                db, highlight_id=str(uuid.uuid4()), user_id=uid, document_id=document,
                page=1, target="robust", sentence=sentence, source="reader",
                rects=[{"x1": 50, "x2": 95, "y1": 80 + 30*i, "y2": 95 + 30*i}],
            )
            ids.append(row["id"])
    first_analysis = threading.Barrier(2)
    analyse = llm_cache.analyse_cluster_assignment
    seen_candidates = []

    def compete(target, normal, sentence, candidates, **kwargs):
        if not candidates:
            first_analysis.wait(timeout=5)
        seen_candidates.append(bool(candidates))
        return analyse(target, normal, sentence, candidates, **kwargs)

    monkeypatch.setattr(llm_cache, "analyse_cluster_assignment", compete)

    def save(highlight_id):
        with sqlite3.connect(app.config["DATABASE"]) as db:
            db.row_factory = sqlite3.Row
            row = db.execute("SELECT * FROM highlights WHERE id=?", (highlight_id,)).fetchone()
            enrich_highlight_row(app, db, row, user_id=uid, document_id=document, mine_article_contexts=False)

    with ThreadPoolExecutor(2) as executor:
        list(executor.map(save, ids))
    assert sorted(seen_candidates) == [False, False, True]
    with sqlite3.connect(app.config["DATABASE"]) as db:
        assert db.execute("SELECT COUNT(DISTINCT card_id), COUNT(*) FROM card_highlights").fetchone() == (1, 2)
        contexts = json.loads(db.execute("SELECT contexts_json FROM cards").fetchone()[0])
        assert {x["id"] for x in contexts} == set(ids)
