"""Reuse verified source contexts without another translation or flashcard."""
from __future__ import annotations

import re
import sqlite3

from articles_to_anki.cards.text import normalize_target, now, source_example_key


def ready_or_reuse(database: sqlite3.Connection, row: sqlite3.Row) -> sqlite3.Row | None:
    """Under a write lock, link an identical unambiguous context to its existing card."""
    current = database.execute(
        "SELECT * FROM highlights WHERE user_id = ? AND id = ?", (row["user_id"], row["id"]),
    ).fetchone()
    if current is None:
        raise LookupError("Highlight no longer exists")
    if current["status"] == "ready":
        return current
    target, sentence = source_example_key(row["target"], row["sentence"])
    # The same surface may occur twice with different senses within one sentence.
    if len(re.findall(r"(?<!\S)" + re.escape(target) + r"(?!\S)", normalize_target(sentence))) != 1:
        return None
    candidates = database.execute(
        """SELECT h.*, l.card_id FROM highlights h
           JOIN card_highlights l ON l.highlight_id = h.id
           JOIN cards c ON c.id = l.card_id AND c.user_id = h.user_id
           WHERE h.user_id = ? AND h.status = 'ready'
             AND h.target = ? COLLATE NOCASE ORDER BY h.created_at, h.id""",
        (row["user_id"], row["target"]),
    )
    matches = [other for other in candidates if " ".join(other["sentence"].casefold().split()) == sentence]
    if len({other["card_id"] for other in matches}) != 1:
        return None
    other = matches[0]
    database.execute("INSERT INTO card_highlights (card_id, highlight_id) VALUES (?, ?)",
                     (other["card_id"], row["id"]))
    database.execute(
        """UPDATE highlights SET translations_json = ?, replacement = ?, alternatives_json = ?,
           status = 'ready', error = NULL, updated_at = ? WHERE id = ?""",
        (other["translations_json"], other["replacement"], other["alternatives_json"], now(), row["id"]),
    )
    return database.execute("SELECT * FROM highlights WHERE id = ?", (row["id"],)).fetchone()
