"""Worker restarts and overlapping web requests must not lose deletion events."""
import sqlite3
from contextlib import closing

from anki_papers_sync_worker.history import store_links
from anki_papers_sync_worker.site_deletions import acknowledge, pending_deletions
from anki_papers_sync_worker.worker import SyncWorker
from articles_to_anki.storage.anki_deletions import record_site_deletion
from test_sync_worker import KEY, insert_card, make_connected_web_state


def test_inflight_link_survives_fk_cascade_and_only_sent_events_are_acknowledged(tmp_path):
    make_connected_web_state(tmp_path)
    path = tmp_path / 'app.sqlite3'
    cid = insert_card(path)
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        uid, scope = db.execute('SELECT user_id,account_key FROM anki_accounts').fetchone()
        record_site_deletion(db, uid, cid, [{'id':'a', 'target':'word', 'sentence':'A word.'}])
        in_progress = pending_deletions(db, uid, scope)
        record_site_deletion(db, uid, cid, [], delete_card=True)
        db.execute('DELETE FROM cards WHERE id=?', (cid,))
        store_links(db, uid, scope, [dict(site_card_id=cid,direction='meaning',note_id=123,
                                           note_guid='discovered-during-sync')], 'now')
        acknowledge(db, in_progress)
        [pending] = pending_deletions(db, uid, scope)
        assert pending.last and pending.guids == {'meaning':'discovered-during-sync'}
        assert pending_deletions(db, uid, 'other-account') == []


def test_worker_restart_requeues_interrupted_deletion_and_respects_live_worker(tmp_path):
    make_connected_web_state(tmp_path)
    path = tmp_path / 'app.sqlite3'
    worker = SyncWorker(path, tmp_path, keys={1: KEY})
    with closing(worker.connect_database()) as db:
        uid = db.execute('SELECT id FROM users').fetchone()[0]
        db.execute("UPDATE sync_jobs SET reason='highlight_deleted',state='running'")
        db.commit()
        with worker._user_lock(uid):
            worker.startup_cleanup()
            assert db.execute('SELECT state FROM sync_jobs').fetchone()[0] == 'running'
        worker.startup_cleanup()
        assert db.execute('SELECT reason,state FROM sync_jobs').fetchone()[:] == ('highlight_deleted','queued')


def test_busy_writer_defers_worker_poll_until_next_tick(tmp_path, monkeypatch):
    from test_sync_worker import FakeAdapter

    make_connected_web_state(tmp_path)
    path = tmp_path / 'app.sqlite3'
    worker = SyncWorker(path, tmp_path, keys={1: KEY}, adapter=FakeAdapter())
    open_db = worker.connect_database

    def open_without_wait():
        db = open_db()
        db.execute('PRAGMA busy_timeout=0')
        return db

    monkeypatch.setattr(worker, 'connect_database', open_without_wait)
    with closing(sqlite3.connect(path)) as writer:
        writer.execute('BEGIN IMMEDIATE')
        assert worker.run_once() is False
        assert writer.execute('SELECT state FROM sync_jobs').fetchone()[0] == 'queued'
        writer.rollback()
        assert worker.run_once() is True
        assert writer.execute('SELECT state FROM sync_jobs').fetchone()[0] == 'succeeded'
