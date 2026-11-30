"""Persist observed note identities and directional deletions for one AnkiWeb account."""
from __future__ import annotations

import sqlite3
from typing import Any

from .site_deletions import remember_inflight_link


def known_links(db: sqlite3.Connection, user_id: int, scope: str) -> list[dict[str, Any]]:
    return [dict(row) for row in db.execute(
        """SELECT site_card_id, direction, note_id, note_guid, field_hash, context_ids_json, deleted_at
           FROM anki_sync_history WHERE user_id=? AND account_key=?""", (user_id, scope)
    )]


def store_links(db: sqlite3.Connection, user_id: int, scope: str, links: list[dict], timestamp: str) -> None:
    # A full download can reassign or swap numeric note IDs while preserving
    # both GUIDs. Remove the old projection as a set inside this transaction
    # before applying new IDs to its unique (user_id, note_id) index.
    db.executemany(
        "DELETE FROM anki_note_links WHERE user_id=? AND site_card_id=? AND direction=?",
        [(user_id, link["site_card_id"], link["direction"]) for link in links],
    )
    for link in links:
        cid, direction = link["site_card_id"], link["direction"]
        if not db.execute("SELECT 1 FROM cards WHERE id=? AND user_id=?", (cid, user_id)).fetchone():
            remember_inflight_link(db, user_id, scope, link)
            continue
        identity = (user_id, scope, cid, direction)
        deleted_at = timestamp if link.get("deleted") or link.get("deleted_at") else None
        persisted = db.execute(
            """INSERT INTO anki_sync_history
               (user_id, account_key, site_card_id, direction, note_id, note_guid, field_hash, context_ids_json, deleted_at)
               VALUES (?,?,?,?,?,?,?,?,?)
               ON CONFLICT(user_id,account_key,site_card_id,direction) DO UPDATE SET
                   note_id=excluded.note_id, note_guid=excluded.note_guid,
                   field_hash=excluded.field_hash, context_ids_json=excluded.context_ids_json,
                   deleted_at=excluded.deleted_at
               WHERE anki_sync_history.deleted_at IS NULL
               RETURNING deleted_at""",
            (*identity,link["note_id"],link["note_guid"],link.get("field_hash"),link.get("context_ids_json"),deleted_at),
        ).fetchone()
        if persisted is not None and persisted[0] is None:
            db.execute(
                """INSERT INTO anki_note_links(user_id,site_card_id,direction,note_id,note_guid,created_at)
                   VALUES(?,?,?,?,?,?) ON CONFLICT(user_id,site_card_id,direction) DO UPDATE SET
                   note_id=excluded.note_id, note_guid=excluded.note_guid""",
                (user_id, cid, direction, link["note_id"], link["note_guid"], timestamp),
            )
