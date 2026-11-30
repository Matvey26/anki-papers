"""Insert one physical selection, reusing reader and PDF marks at that location."""
from __future__ import annotations

import json
import sqlite3

from articles_to_anki.cards.text import normalize_target, now
from articles_to_anki.documents.highlights import highlight_rects_match


def store_highlight(
    database: sqlite3.Connection, *, highlight_id: str, user_id: int, document_id: str,
    target: str, sentence: str, page: int, rects: list[dict[str, float]], source: str,
) -> sqlite3.Row:
    # Reserve the writer slot before the geometric lookup, including across web processes.
    if not database.in_transaction:
        database.execute("BEGIN IMMEDIATE")
    row = database.execute(
        "SELECT * FROM highlights WHERE id = ? AND user_id = ? AND document_id = ?",
        (highlight_id, user_id, document_id),
    ).fetchone()
    if row is not None:
        return row
    candidates = database.execute(
        """SELECT * FROM highlights WHERE user_id = ? AND document_id = ? AND page = ?
           ORDER BY created_at, id""", (user_id, document_id, page),
    )
    normalized = normalize_target(target)
    for candidate in candidates:
        saved_rects = json.loads(candidate["rects_json"])
        if saved_rects == rects or (
            normalized == normalize_target(candidate["target"])
            and highlight_rects_match(rects, saved_rects)
        ):
            return candidate
    timestamp = now()
    database.execute(
        """INSERT INTO highlights
           (id, user_id, document_id, target, sentence, page, rects_json,
            translations_json, replacement, alternatives_json, status, source, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, '[]', '', '[]', 'pending', ?, ?, ?)""",
        (highlight_id, user_id, document_id, target, sentence, page,
         json.dumps(rects, separators=(",", ":")), source, timestamp, timestamp),
    )
    return database.execute("SELECT * FROM highlights WHERE id = ?", (highlight_id,)).fetchone()
