import json
import sqlite3
from datetime import UTC, datetime

import pytest

from articles_to_anki.cards.article_contexts import refresh_article_contexts
from articles_to_anki.extract import DocumentText
from articles_to_anki.sync_queue import enqueue_sync_job
from support_webapp import csrf, identify, install_fake_enrichment, make_app
from test_webapp_highlight_identity import SENTENCE, mark, upload

SECOND = "The robust result confirms the outcome of the independent experiment."


def profile(tmp_path, monkeypatch, second_sentence=SECOND):
    install_fake_enrichment(monkeypatch)
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf(identify(client))
    upload(client, token, "first.pdf")
    upload(client, token, "second.pdf")
    db = sqlite3.connect(app.config["DATABASE"])
    db.row_factory = sqlite3.Row
    docs = [row["id"] for row in db.execute("SELECT id FROM documents ORDER BY name")]
    marks = [mark(client, doc, 0, text) for doc, text in zip(docs, (SENTENCE, second_sentence))]
    (cid,) = db.execute("SELECT id FROM cards").fetchone()
    with db:
        db.execute(
            """INSERT INTO anki_accounts(user_id,state,selected_deck_id,updated_at,account_key)
               VALUES (1,'connected',1,'today','active')"""
        )
        for account in ("active", "other"):
            for side in ("meaning", "recall"):
                db.execute(
                    """INSERT INTO anki_sync_history
                       (user_id,account_key,site_card_id,direction,note_id,note_guid)
                       VALUES (1, ?, ?, ?, 123, ?)""", (account, cid, side, account + "-" + side),
                )
    return db, client, token, docs, marks, cid


def delete(client, doc, mark_id):
    response = client.delete(f"/api/article/{doc}/highlights/{mark_id}",
                             headers={"X-CSRF-Token": csrf(client.get(f"/article/{doc}"))})
    assert response.status_code == 200


@pytest.mark.parametrize("same_sentence", [True, False])
def test_highlight_deletion_snapshots_before_cascade_and_wakes_worker(tmp_path, monkeypatch, same_sentence):
    db, client, token, docs, marks, cid = profile(
        tmp_path, monkeypatch, SENTENCE if same_sentence else SECOND
    )
    with db:
        enqueue_sync_job(db, 1, "rebuild_import", delay_seconds=0)
        enqueue_sync_job(db, 1, "card_saved", delay_seconds=30)
        db.execute("DELETE FROM card_review_queue")
    delete(client, docs[0], marks[0])
    assert [row[0] for row in db.execute("SELECT card_id FROM card_review_queue")] == [cid]
    first = db.execute("SELECT * FROM anki_site_deletions").fetchone()
    assert (first["site_card_id"], first["account_key"], first["delete_card"]) == (cid, "active", 0)
    contexts = json.loads(first["removed_contexts_json"])
    assert [c["sentence"] for c in contexts] == ([] if same_sentence else [SENTENCE])
    assert json.loads(first["note_guids_json"]) == {"meaning": "active-meaning", "recall": "active-recall"}
    assert db.execute("SELECT document_id FROM cards WHERE id=?", (cid,)).fetchone()[0] == docs[1]
    assert db.execute("SELECT id FROM highlights").fetchone()[0] == marks[1]
    with db:
        enqueue_sync_job(db, 1, "card_saved", delay_seconds=30)
    jobs = db.execute("SELECT reason, run_after FROM sync_jobs WHERE state='queued' ORDER BY reason").fetchall()
    assert [j["reason"] for j in jobs] == ["highlight_deleted", "rebuild_import"]
    assert datetime.fromisoformat(jobs[0]["run_after"]) <= datetime.now(UTC)
    with db:
        db.execute("UPDATE anki_sync_history SET deleted_at='earlier' WHERE direction='recall'")
    response = client.post(f"/article/{docs[1]}/delete", data={"csrf_token": token})
    assert response.status_code == 302
    assert db.execute("SELECT count(*) FROM cards").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM card_review_queue").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM anki_sync_history").fetchone()[0] == 0
    events = db.execute("SELECT * FROM anki_site_deletions ORDER BY id").fetchall()
    assert len(events) == 2
    assert events[1]["delete_card"] and events[1]["site_card_id"] == cid
    assert json.loads(events[1]["note_guids_json"]) == {"meaning": "active-meaning"}
    assert json.loads(events[1]["removed_contexts_json"])[0]["id"] == marks[1]
    db.close()


def test_deleting_word_queues_both_sides_without_known_guids_during_first_sync(tmp_path, monkeypatch):
    db, client, token, docs, marks, cid = profile(tmp_path, monkeypatch)
    with db:
        db.execute("DELETE FROM anki_sync_history")
        db.execute("UPDATE anki_accounts SET state='syncing'")
    assert client.post(f"/cards/{cid}/delete", data={"csrf_token": token}).status_code == 302
    event = db.execute("SELECT * FROM anki_site_deletions").fetchone()
    assert event["delete_card"] and json.loads(event["note_guids_json"]) == {}
    assert {c["id"] for c in json.loads(event["removed_contexts_json"])} == set(marks)
    assert db.execute("SELECT count(*) FROM highlights").fetchone()[0] == 0
    assert db.execute("SELECT reason FROM sync_jobs").fetchone()[0] == "highlight_deleted"
    db.close()


def test_removed_example_is_not_mined_again_from_the_pdf(tmp_path, monkeypatch):
    db, client, token, docs, marks, cid = profile(tmp_path, monkeypatch)
    delete(client, docs[1], marks[1])
    from articles_to_anki.cards import article_contexts
    monkeypatch.setattr(article_contexts, "load_or_extract_document_text",
                        lambda *args: DocumentText(text=SECOND, page_ranges=[(0, len(SECOND))],
                                                   hard_page_starts=[False]))

    def no_approval(**kwargs):
        pytest.fail("A manually removed occurrence was offered for mining")

    monkeypatch.setattr(article_contexts, "approve_context_candidates", no_approval)
    assert refresh_article_contexts(db, 1) == set()
    assert SECOND not in db.execute("SELECT contexts_json FROM cards").fetchone()[0]
    db.close()


def test_archived_excerpt_follows_its_last_matching_highlight_into_anki(tmp_path, monkeypatch):
    from contextlib import closing
    from anki.collection import Collection
    from anki_papers_sync_worker.note_matching import semantic_contexts
    from anki_papers_sync_worker.official import OfficialAnkiAdapter
    from anki_papers_sync_worker.site_deletions import apply_site_deletions, pending_deletions
    from anki_papers_sync_worker.state import SyncState
    from test_note_adoption import run

    db, client, _, docs, marks, cid = profile(tmp_path, monkeypatch, SENTENCE)
    mark(client, docs[1], 20, SECOND)
    card = SyncState._cards(db, 1)[0]
    alias = {**card["contexts"][0], "id": "archived-copy", "source": "anki_archive",
             "target": "robust result", "source_context_id": marks[0]}
    independent = {**alias, "id": "independent", "sentence": "Another unrelated but robust result."}
    del independent["source_context_id"]
    card["contexts"].extend([alias, independent])
    with db:
        db.execute("UPDATE cards SET contexts_json=? WHERE id=?", (json.dumps(card["contexts"]), cid))
    with closing(Collection(str(tmp_path / "collection.anki2"))) as col:
        cloud = {**card, "id": "before-reinstallation"}
        notes = [OfficialAnkiAdapter._add_note(col, cloud, side, 1) for side in ("meaning", "recall")]
        links, _, _ = run(col, [card])
        col.db.execute("UPDATE cards SET type=2,queue=2,due=123,ivl=19,reps=11")
        schedule = "SELECT id,nid,queue,due,ivl,reps FROM cards ORDER BY id"
        before = col.db.all(schedule)

        delete(client, docs[0], marks[0])
        card = SyncState._cards(db, 1)[0]
        migrated = next(item for item in card["contexts"] if item["id"] == alias["id"])
        assert migrated["source_context_id"] == marks[1]
        assert pending_deletions(db, 1, "active")[-1].contexts == []
        delete(client, docs[1], marks[1])
        card = SyncState._cards(db, 1)[0]
        assert alias["id"] not in {item["id"] for item in card["contexts"]}
        assert independent in card["contexts"]
        assert [item["id"] for item in card["review_exclusions"]] == [alias["id"]]
        events = pending_deletions(db, 1, "active")
        assert {item["id"] for item in events[-1].contexts} == {marks[1], alias["id"]}
        cards = apply_site_deletions(col, events, [card], links)
        links, _, _ = run(col, cards, links)
        run(col, [card], links)
        assert before == col.db.all(schedule)
        for previous in notes:
            note = col.get_note(previous.id)
            assert note.guid == previous.guid
            for field in note.fields[:2]:
                examples = [item["front"] for item in semantic_contexts(field)]
                assert len(examples) == 2
                assert any("independent experiment" in text for text in examples)
                assert any("unrelated" in text for text in examples)
    db.close()
