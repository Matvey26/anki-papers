"""Preserve reviewed senses and their approved examples in new APKGs."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

from articles_to_anki.cards.text import source_example_key
from articles_to_anki.rebuilding.types import HighlightEntry

_PDF_SOURCES = {"user_pdf", "reader", "pdf_import"}
_MINED_SOURCES = {"article_context", "llm_generated", "anki_archive_mined"}


def reviewed_for_rebuild(db: sqlite3.Connection, uid: int, entries: list[HighlightEntry]):
    columns = {row[1] for row in db.execute("PRAGMA table_info(cards)")}
    if "sense_explanation_ru" not in columns:
        return [], set()
    owners = dict(db.execute(
        """SELECT ch.highlight_id, ch.card_id FROM card_highlights ch
           JOIN cards c ON c.id=ch.card_id WHERE c.user_id=?""", (uid,),
    ))
    # Several PDF selections can point to a single rendered example.
    origins = defaultdict(list)
    ready = {entry.id for entry in entries}
    for entry in entries:
        if entry.id in owners:
            key = source_example_key(entry.target, entry.sentence)
            origins[owners[entry.id], key].append(entry.id)

    cards, used = [], set()
    for row in db.execute(
        """SELECT * FROM cards WHERE user_id=? AND semantic_version=1 AND sense_explanation_ru != ''
           ORDER BY created_at,id""", (uid,),
    ):
        excluded = {
            source_example_key(item["target"], item["sentence"])
            for item in json.loads(row["review_exclusions_json"] or "[]")
        }
        kept, linked = [], set()
        for item in json.loads(row["contexts_json"] or "[]"):
            source = item.get("source")
            if item.get("pending_review") or (source in _MINED_SOURCES and not item.get("reviewed")):
                continue
            key = source_example_key(item["target"], item["sentence"])
            if source in _PDF_SOURCES:
                ids = origins.get((row["id"], key), [])
                if not ids and item.get("id") in ready and item["id"] not in owners:
                    ids = [item["id"]]
                if not ids:
                    continue
                linked.update(ids)
                item = {**item, "source": "user_pdf", "highlight_ids": ids}
            elif key in excluded:
                continue
            kept.append(item)
        if linked:
            cards.append({**dict(row), "contexts_json": json.dumps(kept, ensure_ascii=False)})
            used.update(linked)
    return cards, used
