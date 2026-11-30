"""Keep Anki note identities scoped to the AnkiWeb login across reconnects."""
from __future__ import annotations

import hashlib
import sqlite3

from cryptography.exceptions import InvalidTag

from articles_to_anki.security import EncryptedValue, decrypt_value
from articles_to_anki.sync_queue import enqueue_sync_job


def account_key(user_id: int, login: str) -> str:
    value = f"{user_id}\0{login.strip().casefold()}"
    return hashlib.sha256(value.encode()).hexdigest()


def migrate_anki_history(database: sqlite3.Connection, keys: dict[int, bytes]) -> None:
    database.execute(
        """CREATE TABLE IF NOT EXISTS anki_sync_history (
               user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
               account_key TEXT NOT NULL,
               site_card_id TEXT NOT NULL REFERENCES cards(id) ON DELETE CASCADE,
               direction TEXT NOT NULL CHECK(direction IN ('meaning','recall')),
               note_id INTEGER NOT NULL,
               note_guid TEXT NOT NULL,
               field_hash TEXT,
               context_ids_json TEXT,
               deleted_at TEXT,
               PRIMARY KEY(user_id, account_key, site_card_id, direction)
           )"""
    )
    if "context_ids_json" not in {r[1] for r in database.execute("PRAGMA table_info(anki_sync_history)")}:
        database.execute("ALTER TABLE anki_sync_history ADD COLUMN context_ids_json TEXT")
    if "account_key" not in {r[1] for r in database.execute("PRAGMA table_info(anki_accounts)")}:
        database.execute("ALTER TABLE anki_accounts ADD COLUMN account_key TEXT")
    rows = database.execute(
        """SELECT c.* FROM user_credentials c JOIN anki_accounts a USING (user_id)
           WHERE a.account_key IS NULL"""
    ).fetchall()
    for row in rows:
        uid = row["user_id"]
        if row["key_version"] not in keys:
            continue
        try:
            login = decrypt_value(
                EncryptedValue(row["ankiweb_id_ciphertext"], row["ankiweb_id_nonce"], row["key_version"]),
                user_id=uid, field="ankiweb_id", keys=keys,
            ).decode()
        except (InvalidTag, TypeError, ValueError):
            # An unreadable old credential must not bring down other accounts.
            # A fresh login re-establishes the identity before the worker runs.
            continue
        scope = account_key(uid, login)
        database.execute("UPDATE anki_accounts SET account_key=? WHERE user_id=?", (scope, uid))
        database.execute(
            """INSERT OR IGNORE INTO anki_sync_history
               (user_id, account_key, site_card_id, direction, note_id, note_guid)
               SELECT user_id, ?, site_card_id, direction, note_id, note_guid
               FROM anki_note_links WHERE user_id=?""", (scope, uid),
        )
        # An old pending preview counted each recovered highlight as a new pair.
        # Refresh it before offering deck selection under the new matching rules.
        pending_preview = database.execute(
            """UPDATE anki_accounts SET state='connecting', available_decks_json='[]'
               WHERE user_id=? AND state='awaiting_deck' AND selected_deck_id IS NULL
                 AND NOT EXISTS (SELECT 1 FROM sync_jobs
                                 WHERE user_id=? AND state IN ('queued','running'))""", (uid, uid),
        ).rowcount
        if pending_preview:
            enqueue_sync_job(database, uid, "connect", delay_seconds=0)
