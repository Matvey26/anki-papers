"""Commit complete card reviews using a snapshot of the underlying source evidence."""
from __future__ import annotations

import hashlib
import json
import sqlite3

from articles_to_anki.cards.text import now, source_example_key
from articles_to_anki.enrichment.review import AUTOMATIC_SOURCES, SenseReview
from articles_to_anki.storage.anki_deletions import record_site_deletion
from articles_to_anki.sync_queue import enqueue_sync_job


def review_evidence(card, *, for_model: bool = False) -> list[dict]:
    contexts = json.loads(card["contexts_json"] or "[]")
    if any(not isinstance(item, dict) for item in contexts):
        raise ValueError("A card has invalid source evidence")
    examples = [{key: item.get(key) for key in ("id", "target", "sentence", "source")} for item in contexts]
    if any(not isinstance(value, str) or not value.strip() for item in examples for value in item.values()):
        raise ValueError("A card has incomplete source evidence")
    if not examples or len({item["id"] for item in examples}) != len(examples):
        raise ValueError("A card needs distinct example IDs")
    if for_model:
        for item, context in zip(examples, contexts):
            if context.get("reviewed"):
                item.update(reviewed=True, previous_replacement_ru=context.get("replacement", ""))
    return examples


def evidence_hash(card) -> str:
    evidence = sorted(review_evidence(card), key=lambda item: item["id"])
    content = json.dumps([card["lemma"] or card["target"], evidence], ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()


def apply_review(db: sqlite3.Connection, user_id: int, card_id: str, expected_evidence: str,
                 review: SenseReview, *, enqueue: bool = True) -> str:
    """Stage the verified update and its sync job in the caller's transaction."""
    if not db.in_transaction:
        db.execute("BEGIN IMMEDIATE")
    card = db.execute("SELECT * FROM cards WHERE id=? AND user_id=? AND semantic_version=1",
                      (card_id, user_id)).fetchone()
    if card is None or evidence_hash(card) != expected_evidence:
        return "stale"
    review.validate_examples(review_evidence(card))
    results = {item.id: item for item in review.examples}
    source_contexts = json.loads(card["contexts_json"])
    status, reason = review.status, review.reason
    if status == "ready" and any(item.get("reviewed") and results[item["id"]].action == "exclude"
                                 for item in source_contexts):
        status, reason = "mixed", "Новый разбор расходится с ранее проверенным примером."
    if status != "ready":
        db.execute("""UPDATE cards SET reviewed_evidence=?,review_status=?,review_reason=?
                      WHERE id=? AND user_id=?""", (expected_evidence, status, reason, card_id, user_id))
        return status

    kept, removed = [], []
    examples = {}
    for item in source_contexts:
        result = results[item["id"]]
        if result.action == "exclude":
            removed.append(item)
            continue
        updated = {**item, "replacement": result.replacement_ru, "translations": [result.replacement_ru], "reviewed": True}
        updated.pop("pending_review", None)
        kept.append(updated)
        if item["source"] not in AUTOMATIC_SOURCES:
            examples[source_example_key(item["target"], item["sentence"])] = updated
    # Duplicate occurrences in different articles may point to one displayed example.
    highlights = db.execute(
        """SELECT h.id,h.target,h.sentence FROM highlights h JOIN card_highlights ch ON ch.highlight_id=h.id
           WHERE ch.card_id=? AND h.user_id=?""", (card_id, user_id),
    ).fetchall()
    selected_ids = {item["id"] for item in highlights}
    selected_passages = {source_example_key(item["target"], item["sentence"]) for item in highlights}
    kept_keys = {source_example_key(item["target"], item["sentence"]) for item in kept}
    if any(item["id"] in selected_ids for item in removed):
        raise ValueError("A review cannot discard a linked highlight")
    # Removing a duplicate descriptor must not remove the surviving passage from Anki.
    removed = [item for item in removed if source_example_key(item["target"], item["sentence"]) not in kept_keys]
    if any(source_example_key(item["target"], item["sentence"]) in selected_passages for item in removed):
        raise ValueError("A review cannot discard a linked highlight")
    by_id = {item["id"]: item for item in kept}
    for highlight in highlights:
        item = by_id.get(highlight["id"]) or examples.get(source_example_key(highlight["target"], highlight["sentence"]))
        if item is not None:
            db.execute("UPDATE highlights SET replacement=?,translations_json=?,updated_at=? WHERE id=? AND user_id=?",
                       (item["replacement"], json.dumps(item["translations"], ensure_ascii=False), now(),
                        highlight["id"], user_id))

    exclusions = {source_example_key(c["target"], c["sentence"]): c
                  for c in json.loads(card["review_exclusions_json"] or "[]")}
    for item in removed:
        exclusions[source_example_key(item["target"], item["sentence"])] = item
    for item in kept:
        exclusions.pop(source_example_key(item["target"], item["sentence"]), None)
    contexts_json = json.dumps(kept, ensure_ascii=False)
    signature = evidence_hash({**dict(card), "contexts_json": contexts_json})
    selected = next((item for item in kept if item["source"] not in AUTOMATIC_SOURCES), kept[0])
    anchor = examples.get(source_example_key(card["target"], card["sentence"]), selected)
    db.execute(
        """UPDATE cards SET translations_json=?,replacement=?,sense_explanation_ru=?,contexts_json=?,
               review_exclusions_json=?,reviewed_evidence=?,review_status='ready',review_reason=NULL,
               anki_synced_at=NULL,csv_exported_at=NULL,apkg_exported_at=NULL WHERE id=? AND user_id=?""",
        (json.dumps([review.equivalent_ru], ensure_ascii=False), anchor["replacement"], review.explanation_ru,
         contexts_json, json.dumps(list(exclusions.values()), ensure_ascii=False), signature, card_id, user_id),
    )
    if removed:
        record_site_deletion(db, user_id, card_id, removed, enqueue=False)
    if enqueue and db.execute(
        "SELECT 1 FROM anki_accounts WHERE user_id=? AND state IN ('connected','syncing','error') AND selected_deck_id IS NOT NULL",
        (user_id,),
    ).fetchone():
        enqueue_sync_job(db, user_id, "card_reviewed", delay_seconds=0)
    return "ready"
