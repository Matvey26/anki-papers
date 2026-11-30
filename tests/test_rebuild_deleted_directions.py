import base64
import json
import sqlite3
from contextlib import closing

from articles_to_anki.rebuilding.deletions import rebuild_rows
from support_rebuild import _KEY, _add_highlight, _install_ankiweb_mirror, _read_rebuilt, _site_card_id, _start_rebuild
from support_rebuild_fixtures import _rebuild_download
from support_webapp import csrf, identify, install_fake_enrichment, make_app, pdf_bytes


def test_mixed_rebuild_cluster_keeps_only_eligible_source_contexts_per_side():
    def context(hid, sentence):
        return {"id": hid, "source": "user_pdf", "target": "word", "sentence": sentence,
                "replacement": "слово"}
    contexts = [context("old", "Earlier word."), context("new", "Another word.")]
    card = {"id": "regrouped", "contexts_json": json.dumps(contexts),
            "translations_json": '["слово"]', "sense_definition_en": "test", "family_key": "word"}
    meaning, recall = rebuild_rows(card, {"old": {"meaning"}})
    assert "Earlier" not in meaning["Front"] and "Another" in meaning["Front"]
    assert "Earlier" in recall["Front"] and "Another" in recall["Front"]
    # Identical passages may originate from two site cards. A side remains
    # eligible if either source has it, even if clustering kept just one ID.
    contexts[0]["highlight_ids"] = ["old","same-passage"]
    card["contexts_json"] = json.dumps(contexts)
    assert "Earlier" in rebuild_rows(card, {"old": {"meaning"}})[0]["Front"]


def test_rebuild_excludes_current_account_deletion_and_never_queues_empty_deck(tmp_path, monkeypatch):
    install_fake_enrichment(monkeypatch)
    monkeypatch.setenv("ANKI_CREDENTIAL_KEY", base64.urlsafe_b64encode(_KEY).decode())
    app = make_app(tmp_path, REBUILD_INLINE=True)
    client = app.test_client()
    account = identify(client)
    client.post("/upload/pdf", data={"csrf_token": csrf(account), "file": (pdf_bytes(),"paper.pdf")},
                content_type="multipart/form-data")
    with sqlite3.connect(tmp_path/"app.sqlite3") as db:
        did = db.execute("SELECT id FROM documents WHERE kind='pdf'").fetchone()[0]
    _add_highlight(client,did)
    cid = _site_card_id(tmp_path)
    _install_ankiweb_mirror(tmp_path,cid)
    tombstone = """INSERT INTO anki_sync_history
                   (user_id,account_key,site_card_id,direction,note_id,note_guid,deleted_at)
                   VALUES(1,?,?,?,?,?, 'now')"""
    with sqlite3.connect(tmp_path/"app.sqlite3") as db:
        db.execute("UPDATE anki_accounts SET account_key='current'")
        db.execute(tombstone,("current",cid,"meaning",1,"deleted"))
        db.execute(tombstone,("other",cid,"recall",2,"different-account"))
    _start_rebuild(client,tmp_path,deck_id="2")
    _, download = _rebuild_download(client)
    with closing(_read_rebuilt(tmp_path,download)) as collection:
        assert ["card::recall" in r[0] for r in collection.execute("select tags from notes")] == [True]
        assert collection.execute("SELECT COUNT(*) FROM cards").fetchone()[0] == 1
    with sqlite3.connect(tmp_path/"app.sqlite3") as db:
        db.execute("DELETE FROM sync_jobs")
        db.execute(tombstone,("current",cid,"recall",3,"also-deleted"))
    _start_rebuild(client,tmp_path,deck_id="2")
    with sqlite3.connect(tmp_path/"app.sqlite3") as db:
        status,path,error=db.execute("SELECT state,result_path,error FROM rebuild_jobs ORDER BY created_at DESC LIMIT 1").fetchone()
        assert status=="failed" and path is None and "удалены в Anki" in error
        assert db.execute("SELECT COUNT(*) FROM sync_jobs").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM highlights").fetchone()[0] == 1
