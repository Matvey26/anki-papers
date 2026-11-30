"""Durability and upgrade behavior of the event-driven review queue."""
import json
import sqlite3
import time

from articles_to_anki.cards.review import evidence_hash
from articles_to_anki.storage.card_review_queue import (
    claim_due_review, enqueue_card_review, finish_claim, initialize_review_queue, retry_claim,
)


def open_db(path):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def old_database(path):
    db = open_db(path)
    db.execute("""CREATE TABLE cards (id TEXT PRIMARY KEY, semantic_version INTEGER, lemma TEXT,
                  target TEXT, contexts_json TEXT, reviewed_evidence TEXT)""")
    context = json.dumps([{"id": "reader", "source": "reader", "target": "run", "sentence": "They run."}])
    with db:
        for cid in ("already-reviewed", "pending", "legacy"):
            db.execute("INSERT INTO cards VALUES (?,?,?,?,?,NULL)",
                       (cid, int(cid != "legacy"), "run", "run", context))
        reviewed = db.execute("SELECT * FROM cards WHERE id='already-reviewed'").fetchone()
        db.execute("UPDATE cards SET reviewed_evidence=? WHERE id=?", (evidence_hash(reviewed), reviewed["id"]))
    return db


def test_existing_unreviewed_evidence_migrates_once_and_uncommitted_events_roll_back(tmp_path):
    path = tmp_path / "app.sqlite3"
    with old_database(path) as db:
        initialize_review_queue(db)
    assert [row[0] for row in db.execute("SELECT card_id FROM card_review_queue")] == ["pending"]
    db.execute("DELETE FROM card_review_queue")
    db.commit()
    with db:
        initialize_review_queue(db)
    assert claim_due_review(db, time.time()) is None
    enqueue_card_review(db, "pending")
    db.rollback()
    assert claim_due_review(db, time.time()) is None
    db.close()


def test_competing_workers_reclaim_expired_work_and_reject_obsolete_results(tmp_path):
    path = tmp_path / "app.sqlite3"
    with old_database(path) as db:
        initialize_review_queue(db)
    old = claim_due_review(db, time.time())
    db.close()
    db = open_db(path)
    assert claim_due_review(db, time.time()) is None
    with db:
        enqueue_card_review(db, "pending")  # Same evidence must not disturb the running claim.
        assert db.execute("SELECT lease_token FROM card_review_queue").fetchone()[0] == old.token
        db.execute("UPDATE card_review_queue SET available_at=0")
    replacement = claim_due_review(db, time.time())
    assert replacement.card_id == old.card_id and replacement.token != old.token
    with db:
        assert not finish_claim(db, old)
        retry_claim(db, old)
    assert db.execute("SELECT lease_token FROM card_review_queue").fetchone()[0] == replacement.token
    with db:
        db.execute("DELETE FROM cards WHERE id=?", (replacement.card_id,))
    assert db.execute("SELECT COUNT(*) FROM card_review_queue").fetchone()[0] == 0
    db.close()
