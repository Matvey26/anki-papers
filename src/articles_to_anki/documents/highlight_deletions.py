"""Remove selections and record the corresponding Anki changes in the same transaction."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

from articles_to_anki.cards.text import normalize_target, now, source_example_key
from articles_to_anki.storage.anki_deletions import record_site_deletion
from articles_to_anki.storage.card_review_queue import enqueue_card_review


def _example_key(item) -> tuple[str, str]:
    return source_example_key(item["target"], item["sentence"])


def _removed_highlight(row) -> dict:
    return {
        "id": row["id"], "source": "user_pdf", "target": row["target"], "sentence": row["sentence"],
        "document_id": row["document_id"], "page": row["page"], "replacement": row["replacement"],
        "translations": json.loads(row["translations_json"]),
    }


def delete_site_card(db, card, removed_highlights=()) -> None:
    contexts = json.loads(card["contexts_json"] or "[]")
    evidence = {item["id"]: item for item in contexts if isinstance(item, dict) and item.get("id")}
    for row in removed_highlights:
        evidence.setdefault(row["id"], _removed_highlight(row))
    if not evidence:
        evidence[card["id"]] = _removed_highlight(card)
    record_site_deletion(db, card["user_id"], card["id"], list(evidence.values()), delete_card=True)
    db.execute("DELETE FROM cards WHERE id=? AND user_id=?", (card["id"], card["user_id"]))


def _retain_card(db, card, removed, remaining) -> None:
    contexts = json.loads(card["contexts_json"] or "[]")
    siblings = {_example_key(row): row["id"] for row in remaining}
    removed_keys = {row["id"]: _example_key(row) for row in removed}
    lost_examples = set(removed_keys.values()) - siblings.keys()
    retained = []
    evidence = {}
    for item in contexts:
        if not isinstance(item, dict) or not item.get("target") or not item.get("sentence"):
            retained.append(item)
            continue
        key = _example_key(item)
        origin = removed_keys.get(item.get("source_context_id"))
        if origin in siblings:
            # Another selection of exactly this passage now owns its archived excerpt.
            item = {**item, "source_context_id": siblings[origin]}
        if key in lost_examples or origin in lost_examples:
            if item.get("id"):
                evidence[item["id"]] = item
            continue
        if item.get("id") in removed_keys and key in siblings:
            item = {**item, "id": siblings[key]}
        retained.append(item)
    for row in removed:
        if _example_key(row) in lost_examples:
            evidence.setdefault(row["id"], _removed_highlight(row))
    uid, cid = card["user_id"], card["id"]
    surviving = {_example_key(item) for item in retained
                 if isinstance(item, dict) and item.get("target") and item.get("sentence")}
    withdrawn = [item for item in evidence.values() if _example_key(item) not in surviving]
    record_site_deletion(db, uid, cid, withdrawn)
    anchor = remaining[0]
    if card["semantic_version"] == 1:
        # PDF and recovered Anki may mark different spans at the same location.
        # Retain the archived span's dismissal after the sync outbox is acknowledged.
        exclusions = {_example_key(item): item for item in json.loads(card["review_exclusions_json"] or "[]")}
        for item in withdrawn:
            if item.get("source_context_id") in removed_keys:
                exclusions[_example_key(item)] = item
        db.execute(
            """UPDATE cards SET document_id=?, sentence=?, page=?, contexts_json=?, review_exclusions_json=?,
               csv_exported_at=NULL, apkg_exported_at=NULL, anki_synced_at=NULL
               WHERE id=? AND user_id=?""",
            (anchor["document_id"], anchor["sentence"], anchor["page"],
             json.dumps(retained, ensure_ascii=False), json.dumps(list(exclusions.values()), ensure_ascii=False),
             cid, uid),
        )
        if retained != contexts:
            enqueue_card_review(db, cid)
    else:
        db.execute(
            """UPDATE cards SET document_id=?, target=?, target_normalized=?, sentence=?, page=?,
               anki_synced_at=NULL WHERE id=? AND user_id=?""",
            (anchor["document_id"], anchor["target"], normalize_target(anchor["target"]),
             anchor["sentence"], anchor["page"], cid, uid),
        )


def delete_highlight_rows(
    database: sqlite3.Connection, rows: list[sqlite3.Row], *, user_id: int,
) -> None:
    """Caller commits after any related article/card changes are recorded."""
    if not rows:
        return
    if not database.in_transaction:
        database.execute("BEGIN IMMEDIATE")
    removed_by_card = defaultdict(list)
    timestamp = now()
    for row in rows:
        linked = database.execute(
            """SELECT c.id FROM cards c JOIN card_highlights l ON c.id=l.card_id
               WHERE l.highlight_id=? AND c.user_id=?""", (row["id"], user_id),
        ).fetchone()
        if linked:
            removed_by_card[linked["id"]].append(row)
        target, sentence = _example_key(row) if linked else (None, None)
        database.execute(
            """INSERT INTO deleted_highlights
               (highlight_id,user_id,document_id,created_at,target_key,sentence_key) VALUES (?,?,?,?,?,?)
               ON CONFLICT(highlight_id) DO UPDATE SET
                 target_key=COALESCE(excluded.target_key, deleted_highlights.target_key),
                 sentence_key=COALESCE(excluded.sentence_key, deleted_highlights.sentence_key)""",
            (row["id"], user_id, row["document_id"], timestamp, target, sentence),
        )
        database.execute("DELETE FROM highlights WHERE id=? AND user_id=?", (row["id"], user_id))
    for card_id, removed in removed_by_card.items():
        card = database.execute(
            "SELECT * FROM cards WHERE id=? AND user_id=?", (card_id, user_id),
        ).fetchone()
        remaining = database.execute(
            """SELECT h.* FROM highlights h JOIN card_highlights l ON l.highlight_id=h.id
               WHERE l.card_id=? AND h.user_id=? ORDER BY h.created_at,h.id""", (card_id, user_id),
        ).fetchall()
        if remaining:
            _retain_card(database, card, removed, remaining)
        else:
            delete_site_card(database, card, removed)
