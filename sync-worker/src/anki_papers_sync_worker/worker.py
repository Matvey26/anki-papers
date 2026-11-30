from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import time
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .crypto import load_keys
from .mirror_store import stage_mirror
from .history import known_links as account_links, store_links
from .site_deletions import acknowledge, pending_deletions
from .restart import recover_on_start
from .official import (
    AuthenticationError,
    OfficialAnkiAdapter,
    PermanentSyncError,
)

RETRY_MINUTES = (1, 5, 15, 60)
MAX_ATTEMPTS = 5


def now() -> str:
    return datetime.now(UTC).isoformat()


from .state import SyncState


def completed_card_ids(known: list[dict], observed: list[dict]) -> list[str]:
    """Both directions must have a remote note or a user deletion."""
    completed: dict[str, set[str]] = {}
    for link in [*(item for item in known if item.get("deleted_at")), *observed]:
        completed.setdefault(link["site_card_id"], set()).add(link["direction"])
    return [cid for cid, directions in completed.items() if directions == {"meaning", "recall"}]


class SyncWorker(SyncState):
    def __init__(
        self,
        database_path: Path,
        data_dir: Path,
        *,
        keys: dict[int, bytes] | None = None,
        adapter: Any | None = None,
        worker_name: str = "anki-sync-1",
    ) -> None:
        self.database_path = database_path.resolve()
        self.data_dir = data_dir.resolve()
        self.keys = keys or load_keys()
        self.adapter = adapter or OfficialAnkiAdapter()
        self.worker_name = worker_name
        self.work_root = self.data_dir / "anki_work"
        self.mirror_root = self.data_dir / "anki_mirrors"
        self.lock_root = self.data_dir / "anki_locks"
        self.work_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.mirror_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.lock_root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def startup_cleanup(self) -> None:
        recover_on_start(self)

    def connect_database(self) -> sqlite3.Connection:
        database = sqlite3.connect(self.database_path, timeout=10)
        database.row_factory = sqlite3.Row
        database.execute("PRAGMA foreign_keys = ON")
        return database

    def heartbeat(self, database: sqlite3.Connection) -> None:
        database.execute(
            """INSERT INTO worker_heartbeat(worker_name, updated_at) VALUES (?, ?)
               ON CONFLICT(worker_name) DO UPDATE SET updated_at = excluded.updated_at""",
            (self.worker_name, now()),
        )
        database.commit()

    def run_once(self) -> bool:
        with closing(self.connect_database()) as database, database:
            try:
                self.heartbeat(database)
                job = self._claim_job(database)
            except sqlite3.OperationalError as exc:
                # Another writer can hold SQLite during this poll. No job was
                # started, so leave the queue intact and poll again.
                if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                database.rollback()
                return False
            if job is None:
                return False
            try:
                with self._user_lock(int(job["user_id"])):
                    active = database.execute(
                        "SELECT 1 FROM sync_jobs WHERE id=? AND state='running'", (job["id"],)
                    ).fetchone()
                    if active:
                        self._process(database, job)
            except Exception as exc:  # Job boundary; don't log credentials or backend details.
                database.rollback()
                database.execute("BEGIN IMMEDIATE")
                active = database.execute(
                    "SELECT 1 FROM sync_jobs WHERE id = ? AND state = 'running'", (job["id"],)
                ).fetchone()
                if active:
                    self._record_failure(database, job, exc)
            return True

    @contextmanager
    def _user_lock(self, user_id: int, *, blocking: bool = True):
        import fcntl

        lock_path = self.lock_root / f"{user_id}.lock"
        with lock_path.open("a+b") as handle:
            os.chmod(lock_path, 0o600)
            flags = fcntl.LOCK_EX if blocking else fcntl.LOCK_EX | fcntl.LOCK_NB
            fcntl.flock(handle.fileno(), flags)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)

    def _claim_job(self, database: sqlite3.Connection) -> sqlite3.Row | None:
        database.execute("BEGIN IMMEDIATE")
        job = database.execute(
            """SELECT * FROM sync_jobs
               WHERE state = 'queued' AND run_after <= ?
               ORDER BY run_after, created_at LIMIT 1""",
            (now(),),
        ).fetchone()
        if job is None:
            database.commit()
            return None
        database.execute(
            """UPDATE sync_jobs SET state = 'running', attempts = attempts + 1,
               started_at = ?, updated_at = ? WHERE id = ? AND state = 'queued'""",
            (now(), now(), job["id"]),
        )
        database.commit()
        return database.execute("SELECT * FROM sync_jobs WHERE id = ?", (job["id"],)).fetchone()

    def _process(self, database: sqlite3.Connection, job: sqlite3.Row) -> None:
        user_id = int(job["user_id"])
        database.execute("BEGIN")
        credentials = database.execute(
            "SELECT * FROM user_credentials WHERE user_id = ?", (user_id,)
        ).fetchone()
        account = database.execute(
            "SELECT * FROM anki_accounts WHERE user_id = ?", (user_id,)
        ).fetchone()
        if credentials is None or account is None:
            self._cancel_job(database, job)
            return
        cards = self._cards(database, user_id)
        scope = account["account_key"]
        if not scope:
            raise PermanentSyncError("missing_account_identity")
        known_links = account_links(database, user_id, scope)
        deletions = pending_deletions(database, user_id, scope)
        database.commit()
        temporary = Path(tempfile.mkdtemp(prefix=f"user-{user_id}-", dir=self.work_root))
        os.chmod(temporary, 0o700)
        collection_path = temporary / "collection.anki2"
        try:
            if job["reason"] == "connect" or account["state"] == "connecting" or not account["mirror_path"]:
                username, password = self._decrypt_login(credentials)
                result = self.adapter.connect(
                    collection_path, username, password, cards, known_links
                )
                database.execute("BEGIN IMMEDIATE")
                if not self._connection_exists(database, user_id, credentials["updated_at"]):
                    self._cancel_job(database, job)
                    return
                if isinstance(self.adapter, OfficialAnkiAdapter):
                    from .recovered import adopt_recovered_clusters, preview_adopted

                    if adopt_recovered_clusters(database, user_id, collection_path, known_links):
                        links, existing, missing = preview_adopted(
                            self.adapter, collection_path, self._cards(database, user_id), known_links
                        )
                        result = replace(result, links=links, existing=existing, missing=missing)
                self._store_credentials(database, user_id, username, password, result.hkey)
                with stage_mirror(
                    database, self.mirror_root, user_id, self.keys, collection_path, account["mirror_path"]
                ) as mirror:
                    store_links(database, user_id, scope, result.links, now())
                    database.execute(
                        """UPDATE anki_accounts SET state = 'awaiting_deck',
                           available_decks_json = ?, mirror_path = ?, mirror_nonce = ?,
                           mirror_key_version = ?, preview_existing = ?, preview_missing = ?,
                           last_error = NULL, updated_at = ? WHERE user_id = ?""",
                        (
                            json.dumps(result.decks, ensure_ascii=False),
                            str(mirror[0]), mirror[1], mirror[2],
                            result.existing, result.missing, now(), user_id,
                        ),
                    )
                    self._finish_success(database, job)
                return
            self._restore_mirror(account, user_id, collection_path)
            shutil.copy2(collection_path, temporary / "collection.backup.anki2")
            if job["reason"] == "rebuild_import":
                self._import_rebuild_job(
                    database, job, credentials, account, user_id, collection_path
                )
                return
            if not account["selected_deck_id"]:
                raise PermanentSyncError("deck_not_selected")
            database.execute(
                "UPDATE anki_accounts SET state = 'syncing', last_error = NULL, updated_at = ? WHERE user_id = ?",
                (now(), user_id),
            )
            database.commit()
            refreshed_hkey = None
            hkey = self._decrypt_hkey(credentials)
            def sync_with_key(key):
                return self.adapter.sync(
                    collection_path, key, int(account["selected_deck_id"]), cards, known_links,
                    **({"deletions": deletions} if deletions else {}),
                )

            try:
                result = sync_with_key(hkey)
            except AuthenticationError:
                username, password = self._decrypt_login(credentials)
                refreshed_hkey = self.adapter.login(collection_path, username, password)
                result = sync_with_key(refreshed_hkey)
            database.execute("BEGIN IMMEDIATE")
            if not self._connection_exists(database, user_id, credentials["updated_at"]):
                self._cancel_job(database, job)
                return
            if refreshed_hkey is not None:
                self._store_credentials(
                    database, user_id, username, password, refreshed_hkey
                )
            with stage_mirror(
                database, self.mirror_root, user_id, self.keys, collection_path, account["mirror_path"]
            ) as mirror:
                store_links(database, user_id, scope, result.links, now())
                acknowledge(database, deletions)
                timestamp = now()
                database.executemany(
                    "UPDATE cards SET anki_synced_at = ? WHERE user_id = ? AND id = ?",
                    [(timestamp, user_id, cid) for cid in completed_card_ids(known_links, result.links)],
                )
                database.execute(
                    """UPDATE anki_accounts SET state = 'connected', available_decks_json = ?,
                       mirror_path = ?, mirror_nonce = ?, mirror_key_version = ?,
                       last_success_at = ?, last_error = NULL, last_added_count = ?, updated_at = ?
                       WHERE user_id = ?""",
                    (
                        json.dumps(result.decks, ensure_ascii=False), str(mirror[0]), mirror[1], mirror[2],
                        timestamp, result.added, timestamp, user_id,
                    ),
                )
                database.execute(
                    "UPDATE user_credentials SET state = 'active', auth_failures = 0, updated_at = ? WHERE user_id = ?",
                    (timestamp, user_id),
                )
                self._finish_success(database, job)
        finally:
            shutil.rmtree(temporary, ignore_errors=True)

    def _import_rebuild_job(
        self,
        database: sqlite3.Connection,
        job: sqlite3.Row,
        credentials: sqlite3.Row,
        account: sqlite3.Row,
        user_id: int,
        collection_path: Path,
    ) -> None:
        """Push the latest successful rebuild into the AnkiWeb mirror."""
        rebuild = database.execute(
            """SELECT id, result_path FROM rebuild_jobs
               WHERE user_id = ? AND state = 'succeeded'
               ORDER BY created_at DESC LIMIT 1""",
            (user_id,),
        ).fetchone()
        if rebuild is None or not rebuild["result_path"]:
            self._cancel_job(database, job)
            return
        apkg_path = Path(rebuild["result_path"]).resolve()
        if Path(self.data_dir / "rebuilds").resolve() not in apkg_path.parents:
            self._cancel_job(database, job)
            return
        database.execute(
            "UPDATE anki_accounts SET state = 'syncing', last_error = NULL, updated_at = ? WHERE user_id = ?",
            (now(), user_id),
        )
        database.commit()
        hkey = self._decrypt_hkey(credentials)
        refreshed_hkey = None
        try:
            result = self.adapter.import_rebuild(collection_path, apkg_path, hkey)
        except AuthenticationError:
            username, password = self._decrypt_login(credentials)
            refreshed_hkey = self.adapter.login(collection_path, username, password)
            result = self.adapter.import_rebuild(collection_path, apkg_path, refreshed_hkey)
        database.execute("BEGIN IMMEDIATE")
        if not self._connection_exists(database, user_id, credentials["updated_at"]):
            self._cancel_job(database, job)
            return
        if refreshed_hkey is not None:
            self._store_credentials(
                database, user_id, username, password, refreshed_hkey
            )
        with stage_mirror(
            database, self.mirror_root, user_id, self.keys, collection_path, account["mirror_path"]
        ) as mirror:
            timestamp = now()
            database.execute(
                """UPDATE anki_accounts SET state = 'connected', available_decks_json = ?,
                   mirror_path = ?, mirror_nonce = ?, mirror_key_version = ?,
                   last_success_at = ?, last_error = NULL, last_added_count = 0, updated_at = ?
                   WHERE user_id = ?""",
                (
                    json.dumps(result.decks, ensure_ascii=False), str(mirror[0]), mirror[1], mirror[2],
                    timestamp, timestamp, user_id,
                ),
            )
            database.execute(
                "UPDATE user_credentials SET state = 'active', auth_failures = 0, updated_at = ? WHERE user_id = ?",
                (timestamp, user_id),
            )
            database.execute(
                "UPDATE rebuild_jobs SET uploaded_to = ?, updated_at = ? WHERE id = ?",
                (timestamp, timestamp, rebuild["id"]),
            )
            self._finish_success(database, job)

def run_forever(worker: SyncWorker, poll_seconds: float = 2.0) -> None:
    worker.startup_cleanup()
    while True:
        worked = worker.run_once()
        if not worked:
            time.sleep(poll_seconds)
