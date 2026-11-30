"""Process reviews requested by changes to individual cards, outside the web request."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
import time
from collections import Counter
from contextlib import closing
from pathlib import Path

from articles_to_anki.cards.review import apply_review, evidence_hash, review_evidence
from articles_to_anki.enrichment.prompts import DEFAULT_SEMANTIC_MODEL
from articles_to_anki.enrichment.review import review_sense
from articles_to_anki.storage.card_review_queue import (
    ReviewClaim,
    claim_due_review,
    enqueue_card_review,
    finish_claim,
    retry_claim,
)

LOGGER = logging.getLogger(__name__)


def _review_claim(db: sqlite3.Connection, claim: ReviewClaim, api_key: str, model: str, reviewer) -> str:
    card = db.execute(
        """SELECT c.* FROM cards c JOIN card_review_queue q ON q.card_id=c.id
           WHERE c.id=? AND c.semantic_version=1 AND q.lease_token=?""", (claim.card_id, claim.token),
    ).fetchone()
    digest = evidence_hash(card) if card is not None else None
    if card is None or digest == card["reviewed_evidence"]:
        with db:
            finished = finish_claim(db, claim)
        return "unchanged" if finished and card is not None else "stale"
    previous = None
    if card["sense_explanation_ru"]:
        previous = {"equivalents_ru": json.loads(card["translations_json"]),
                    "explanation_ru": card["sense_explanation_ru"]}
    review = reviewer(card["lemma"] or card["target"], review_evidence(card, for_model=True),
                      api_key=api_key, model=model, previous=previous)
    with db:
        # Claim acknowledgement, source check, edits and Anki sync are one write transaction.
        if not finish_claim(db, claim):
            return "stale"
        latest = db.execute("SELECT reviewed_evidence FROM cards WHERE id=?", (claim.card_id,)).fetchone()
        if latest is None:
            return "stale"
        result = "stale"
        if latest[0] == card["reviewed_evidence"]:
            result = apply_review(db, card["user_id"], claim.card_id, digest, review)
        if result == "stale":
            enqueue_card_review(db, claim.card_id)
        return result


def review_changed_cards(db: sqlite3.Connection, *, api_key: str, model: str, reviewer=review_sense) -> Counter:
    """Drain currently due card events. Events received mid-review stay due for the next pass."""
    due_by = time.time()
    counts = Counter()
    while claim := claim_due_review(db, due_by):
        try:
            result = _review_claim(db, claim, api_key, model, reviewer)
        except Exception as exc:
            # Provider errors can contain private source text.
            LOGGER.warning("Review of card %s failed (%s)", claim.card_id, type(exc).__name__)
            with db:
                retry_claim(db, claim)
            result = "failed"
        counts[result] += 1
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--once", action="store_true", help="Drain reviews that are currently due and exit.")
    args = parser.parse_args()
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        parser.exit(1, "OPENROUTER_API_KEY is missing.\n")
    model = os.environ.get("OPENROUTER_SEMANTIC_MODEL", DEFAULT_SEMANTIC_MODEL)
    uri = (args.data_dir / "app.sqlite3").resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        while True:
            counts = review_changed_cards(db, api_key=api_key, model=model)
            if counts or args.once:
                print("Card review", dict(counts), flush=True)
            if args.once:
                return int(bool(counts["failed"]))
            if not counts:
                time.sleep(1)


if __name__ == "__main__":
    raise SystemExit(main())
