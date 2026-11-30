"""Recover interrupted sync jobs while respecting active workers' per-user locks."""
from __future__ import annotations

import shutil
from collections import defaultdict
from contextlib import closing


def recover_on_start(worker):
    scratch = defaultdict(list)
    for path in worker.work_root.iterdir():
        prefix, _, suffix = path.name.partition('-')
        uid = suffix.partition('-')[0]
        if prefix == 'user' and uid.isdecimal():
            scratch[int(uid)].append(path)
    with closing(worker.connect_database()) as db:
        users = set(scratch)
        users.update(r[0] for r in db.execute("SELECT DISTINCT user_id FROM sync_jobs WHERE state='running'"))
        for uid in users:
            try:
                with worker._user_lock(uid, blocking=False):
                    for path in scratch[uid]:
                        if path.is_dir() and not path.is_symlink():
                            shutil.rmtree(path)
                    _requeue(db, uid)
            except BlockingIOError:
                continue


def _requeue(db, uid):
    db.execute('BEGIN IMMEDIATE')
    with db:
        jobs = db.execute(
            "SELECT id,reason,run_after FROM sync_jobs WHERE user_id=? AND state='running' ORDER BY created_at", (uid,)
        ).fetchall()
        for job in jobs:
            existing = db.execute(
                """SELECT id FROM sync_jobs WHERE user_id=? AND state='queued'
                   AND (reason='rebuild_import')=?""", (uid, job['reason'] == 'rebuild_import'),
            ).fetchone()
            if existing:
                db.execute("UPDATE sync_jobs SET state='cancelled',error_code='coalesced' WHERE id=?", (job['id'],))
                # Pull forward newer work when an interrupted job needs delivery.
                db.execute("UPDATE sync_jobs SET run_after=MIN(run_after,?) WHERE id=?",
                           (job['run_after'], existing['id']))
            else:
                db.execute("UPDATE sync_jobs SET state='queued',started_at=NULL WHERE id=?", (job['id'],))
