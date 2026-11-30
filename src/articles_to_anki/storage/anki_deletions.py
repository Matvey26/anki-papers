"""Remember user-initiated changes until AnkiWeb confirms them."""
from __future__ import annotations

import json
import sqlite3

from articles_to_anki.sync_queue import enqueue_sync_job


def record_site_deletion(
    db: sqlite3.Connection, user_id: int, card_id: str, removed_contexts: list[dict],
    *, delete_card: bool = False, enqueue: bool = True,
) -> None:
    """Snapshot the active account's note identities before deleting their foreign keys."""
    account = db.execute(
        "SELECT account_key, state, selected_deck_id FROM anki_accounts WHERE user_id=?",
        (user_id,),
    ).fetchone()
    if account is None or not account["account_key"]:
        return
    scope = account["account_key"]
    guids = dict(db.execute(
        """WITH history AS (
               SELECT direction,note_guid,deleted_at FROM anki_sync_history
               WHERE user_id=? AND account_key=? AND site_card_id=?
           )
           SELECT direction,note_guid FROM history WHERE deleted_at IS NULL
           UNION ALL
           SELECT direction,note_guid FROM anki_note_links
           WHERE user_id=? AND site_card_id=? AND direction NOT IN (SELECT direction FROM history)""",
        (user_id, scope, card_id, user_id, card_id),
    ))
    db.execute(
        """INSERT INTO anki_site_deletions
           (user_id, account_key, site_card_id, delete_card, removed_contexts_json, note_guids_json)
           VALUES (?,?,?,?,?,?)""",
        (user_id, scope, card_id, delete_card, json.dumps(removed_contexts, ensure_ascii=False),
         json.dumps(guids)),
    )
    if enqueue and account["selected_deck_id"] and account["state"] in {"connected", "syncing", "error"}:
        enqueue_sync_job(db, user_id, "highlight_deleted", delay_seconds=0)


def dismissed_examples(db: sqlite3.Connection, user_id: int) -> set[tuple[str, str]]:
    """Examples explicitly removed from a PDF must not reappear through automatic mining."""
    return {tuple(row) for row in db.execute(
        """SELECT DISTINCT target_key, sentence_key FROM deleted_highlights
           WHERE user_id=? AND target_key IS NOT NULL""", (user_id,),
    )}
