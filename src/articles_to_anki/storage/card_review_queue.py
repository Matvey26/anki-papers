"""Persist the latest requested review of each semantic card in its writer's transaction."""
from __future__ import annotations

import sqlite3
import time
import uuid
from dataclasses import dataclass

from articles_to_anki.cards.review import evidence_hash

# A review can make two provider calls, each with a 90-second timeout.
LEASE_SECONDS = 300
EVIDENCE_COLUMNS = "id, lemma, target, contexts_json, reviewed_evidence"


def initialize_review_queue(db: sqlite3.Connection) -> None:
    """Carry over outstanding work from the former nightly scan once, atomically."""
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='card_review_queue'").fetchone():
        return
    db.execute("""CREATE TABLE card_review_queue (
        card_id TEXT PRIMARY KEY REFERENCES cards(id) ON DELETE CASCADE,
        evidence TEXT NOT NULL,
        available_at REAL NOT NULL,
        lease_token TEXT,
        attempts INTEGER NOT NULL DEFAULT 0
    )""")
    db.execute("CREATE INDEX idx_card_review_due ON card_review_queue(available_at, card_id)")
    for row in db.execute(f"SELECT {EVIDENCE_COLUMNS} FROM cards WHERE semantic_version=1"):
        _enqueue_evidence(db, row)


def _enqueue_evidence(db: sqlite3.Connection, card) -> None:
    try:
        digest = evidence_hash(card)
    except (TypeError, ValueError):
        # A malformed legacy card must not block installation or other cards.
        # The worker will report this card's error and retry with backoff.
        digest = ""
    if digest and card["reviewed_evidence"] == digest:
        db.execute("DELETE FROM card_review_queue WHERE card_id=?", (card["id"],))
        return
    db.execute(
        """INSERT INTO card_review_queue (card_id,evidence,available_at) VALUES (?,?,?)
           ON CONFLICT(card_id) DO UPDATE SET evidence=excluded.evidence, available_at=excluded.available_at,
               attempts=0, lease_token=NULL
           WHERE card_review_queue.evidence != excluded.evidence""",
        (card["id"], digest, time.time()),
    )


def enqueue_card_review(db: sqlite3.Connection, card_id: str) -> None:
    """Schedule a change, coalescing duplicate events and superseding obsolete model calls."""
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    card = db.execute(
        f"SELECT {EVIDENCE_COLUMNS} FROM cards WHERE id=? AND semantic_version=1", (card_id,)
    ).fetchone()
    if card is not None:
        _enqueue_evidence(db, card)


@dataclass(frozen=True)
class ReviewClaim:
    card_id: str
    token: str
    attempts: int


def claim_due_review(db: sqlite3.Connection, due_by: float) -> ReviewClaim | None:
    while True:
        # An idle worker only reads the queue's due-time index.
        row = db.execute(
            """SELECT card_id FROM card_review_queue WHERE available_at<=?
               ORDER BY available_at,card_id LIMIT 1""", (due_by,),
        ).fetchone()
        if row is None:
            return None
        token = uuid.uuid4().hex
        with db:
            claimed = db.execute(
                """UPDATE card_review_queue SET available_at=?, lease_token=?
                   WHERE card_id=? AND available_at<=? RETURNING attempts""",
                (time.time() + LEASE_SECONDS, token, row[0], due_by),
            ).fetchone()
        if claimed is not None:
            return ReviewClaim(row[0], token, claimed[0])


def finish_claim(db: sqlite3.Connection, claim: ReviewClaim) -> bool:
    """A superseded claim may neither update a card nor dismiss a newer job."""
    return bool(db.execute(
        "DELETE FROM card_review_queue WHERE card_id=? AND lease_token=?", (claim.card_id, claim.token),
    ).rowcount)


def retry_claim(db: sqlite3.Connection, claim: ReviewClaim) -> None:
    delay = min(3600, 30 * 2 ** min(claim.attempts, 7))
    db.execute(
        """UPDATE card_review_queue SET attempts=attempts+1, available_at=?, lease_token=NULL
           WHERE card_id=? AND lease_token=?""",
        (time.time() + delay, claim.card_id, claim.token),
    )
