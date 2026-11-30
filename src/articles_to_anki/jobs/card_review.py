"""Review new or changed semantic evidence once, with no write lock during API calls."""
from __future__ import annotations

import argparse
import json
import logging
import os
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from articles_to_anki.cards.review import apply_review, evidence_hash, review_evidence
from articles_to_anki.enrichment.prompts import DEFAULT_SEMANTIC_MODEL
from articles_to_anki.enrichment.review import review_sense

LOGGER = logging.getLogger(__name__)


def review_changed_cards(db: sqlite3.Connection, *, api_key: str, model: str, reviewer=review_sense) -> Counter:
    ids = db.execute("SELECT id FROM cards WHERE semantic_version=1 ORDER BY user_id,created_at,id").fetchall()
    counts = Counter()
    for (card_id,) in ids:
        card = db.execute("SELECT * FROM cards WHERE id=?", (card_id,)).fetchone()
        try:
            if card is None:
                continue
            digest = evidence_hash(card)
            if card["reviewed_evidence"] == digest:
                counts["unchanged"] += 1
                continue
            previous = None
            if card["sense_explanation_ru"]:
                previous = {"equivalents_ru": json.loads(card["translations_json"]),
                            "explanation_ru": card["sense_explanation_ru"]}
            review = reviewer(card["lemma"] or card["target"], review_evidence(card, for_model=True),
                              api_key=api_key, model=model, previous=previous)
            with db:
                db.execute("BEGIN IMMEDIATE")
                latest = db.execute("SELECT reviewed_evidence FROM cards WHERE id=?", (card_id,)).fetchone()
                if latest is None or latest[0] != card["reviewed_evidence"]:
                    counts["stale"] += 1
                    continue
                result = apply_review(db, card["user_id"], card_id, digest, review)
            counts[result] += 1
        except Exception as exc:
            # The provider's error body and model output can contain private source text.
            LOGGER.warning("Review of card %s failed (%s)", card_id, type(exc).__name__)
            counts["failed"] += 1
            if getattr(exc.__cause__, "code", None) in {401, 402, 403, 429}:
                break
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    args = parser.parse_args()
    api_key = os.environ.get("OPENROUTER_API_KEY")
    if not api_key:
        parser.exit(1, "OPENROUTER_API_KEY is missing.\n")
    model = os.environ.get("OPENROUTER_SEMANTIC_MODEL", DEFAULT_SEMANTIC_MODEL)
    # Refuse to create a new, empty DB if the deployment path is wrong.
    uri = (args.data_dir / "app.sqlite3").resolve().as_uri() + "?mode=rw"
    with closing(sqlite3.connect(uri, uri=True, timeout=30)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        counts = review_changed_cards(db, api_key=api_key, model=model)
    print("Card review", dict(counts))
    return int(bool(counts["failed"]))


if __name__ == "__main__":
    raise SystemExit(main())
