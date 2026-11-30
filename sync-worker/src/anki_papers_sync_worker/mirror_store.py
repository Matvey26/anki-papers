"""Publish encrypted Anki mirrors without replacing bytes referenced by SQLite."""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import uuid
from contextlib import contextmanager
from itertools import islice
from pathlib import Path

from .crypto import encrypt

LOGGER = logging.getLogger(__name__)


def _prune_unreferenced(database, directory, user_id, candidate, predecessor):
    # The caller still holds the worker's per-user lock. Generation filenames
    # are never reused. Check all accounts in case a legacy path is shared.
    names = re.compile(rf"{user_id}\.(?:[0-9a-f]{{32}}\.)?anki2\.enc\Z")
    paths = [candidate]
    if predecessor:
        paths.append(Path(predecessor))
    # Also collect a bounded number of this user's unreferenced files left by
    # a previous process death before/after commit.
    paths.extend(islice(directory.glob(f"{user_id}.*.anki2.enc"), 8))
    for path in set(paths):
        if path.parent != directory or not names.fullmatch(path.name):
            continue
        if not database.execute("SELECT 1 FROM anki_accounts WHERE mirror_path=?", (str(path),)).fetchone():
            path.unlink(missing_ok=True)


@contextmanager
def stage_mirror(database, directory: Path, user_id: int, keys, plaintext: Path, predecessor):
    """The caller commits the new path, nonce and key version in its active transaction."""
    if not database.in_transaction:
        raise RuntimeError("A mirror update requires an active database transaction")
    data = encrypt(plaintext.read_bytes(), user_id, "collection_mirror", keys)
    path = directory / f"{user_id}.{uuid.uuid4().hex}.anki2.enc"
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data.ciphertext)
            stream.flush()
            os.fsync(stream.fileno())
        dir_fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
        yield path, data.nonce, data.key_version
        if database.in_transaction:
            raise RuntimeError("Mirror transaction did not commit")
    except BaseException:
        database.rollback()
        raise
    finally:
        try:
            _prune_unreferenced(database, directory, user_id, path, predecessor)
        except (OSError, sqlite3.Error):
            # The durable database reference wins even if cleanup must wait.
            LOGGER.warning("Encrypted mirror cleanup deferred for user %d", user_id)
