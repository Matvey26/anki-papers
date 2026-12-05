"""Store each feedback report and its original screenshots in one backup-safe transaction."""
from __future__ import annotations

import sqlite3
from typing import NamedTuple


class Screenshot(NamedTuple):
    filename: str
    media_type: str
    content: bytes


class FeedbackConflict(Exception):
    pass


class GuestFeedbackLimit(Exception):
    pass


def save_feedback(
    db: sqlite3.Connection, *, report_id: str, user_id: int | None, guest_bucket: str | None,
    kind: str, message: str, page: str, created_at: str, screenshots: list[Screenshot],
) -> bool:
    """Return False when a browser retries a submission that was already committed."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        previous = db.execute(
            "SELECT user_id, kind, message, page FROM feedback_reports WHERE id = ?", (report_id,),
        ).fetchone()
        if previous is not None:
            if tuple(previous) != (user_id, kind, message, page):
                raise FeedbackConflict
            files = db.execute(
                """SELECT filename, media_type, content FROM feedback_screenshots
                   WHERE report_id = ? ORDER BY position""", (report_id,),
            )
            if [tuple(row) for row in files] != screenshots:
                raise FeedbackConflict
            return False
        if guest_bucket is not None:
            count = db.execute(
                "SELECT COUNT(*) FROM feedback_reports WHERE guest_bucket = ?", (guest_bucket,),
            ).fetchone()[0]
            if count >= 5:
                raise GuestFeedbackLimit
        db.execute(
            """INSERT INTO feedback_reports (id, user_id, guest_bucket, kind, message, page, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (report_id, user_id, guest_bucket, kind, message, page, created_at),
        )
        db.executemany(
            """INSERT INTO feedback_screenshots (report_id, position, filename, media_type, content)
               VALUES (?, ?, ?, ?, ?)""",
            ((report_id, index, *image) for index, image in enumerate(screenshots)),
        )
    return True
