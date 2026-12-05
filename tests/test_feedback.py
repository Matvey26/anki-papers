import io
import sqlite3
import uuid

import pytest
from support_webapp import csrf, identify, make_app, screenshot_bytes

from articles_to_anki.web.routes.feedback import MAX_FILE_BYTES, MAX_FILES


def send(client, token, *, report_id=None, message="", files=(), kind="bug", page="/login"):
    return client.post("/api/feedback", headers={"X-CSRF-Token": token}, data={
        "id": report_id or str(uuid.uuid4()), "kind": kind, "message": message, "page": page,
        "screenshots": [(io.BytesIO(data), name) for name, data in files],
    })


def test_report_is_atomic_and_retry_returns_the_same_receipt(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf(identify(client))
    report_id = str(uuid.uuid4())
    files = [("экран.png", screenshot_bytes()), ("экран.jpg", screenshot_bytes("JPEG"))]
    params = dict(report_id=report_id, message="Пропал перевод", files=files, page="/article/test?page=3")
    first = send(client, token, **params)
    assert first.status_code == 201 and first.json["id"] == report_id
    again = send(client, token, **params)
    assert again.status_code == 200 and again.json == first.json
    assert send(client, token, **(params | {"files": files[:1]})).status_code == 409
    with sqlite3.connect(app.config["DATABASE"]) as db:
        assert db.execute(
            "SELECT kind, message, page, username FROM feedback_reports JOIN users ON users.id = user_id"
        ).fetchall() == [("bug", "Пропал перевод", "/article/test", "reader")]
        assert db.execute(
            "SELECT filename, media_type, content FROM feedback_screenshots ORDER BY position"
        ).fetchall() == [(files[0][0], "image/png", files[0][1]), (files[1][0], "image/jpeg", files[1][1])]


def test_text_only_and_screenshot_only(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf(client.get("/login"))
    text = send(client, token, kind="idea", message="Увеличить шрифт")
    image = send(client, token, files=[("image.webp", screenshot_bytes("WEBP"))])
    assert text.status_code == image.status_code == 201
    with sqlite3.connect(app.config["DATABASE"]) as db:
        assert db.execute(
            "SELECT user_id, kind, message FROM feedback_reports WHERE id=?", (text.json["id"],),
        ).fetchone() == (None, "idea", "Увеличить шрифт")
        assert db.execute(
            "SELECT media_type FROM feedback_screenshots WHERE report_id=?", (image.json["id"],),
        ).fetchone() == ("image/webp",)


@pytest.mark.parametrize("problem, status", [
    ("empty", 400), ("csrf", 400), ("kind", 400), ("invalid_image", 400),
    ("too_many", 400), ("too_large", 413),
])
def test_invalid_request_saves_nothing(tmp_path, problem, status):
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf(client.get("/login"))
    good = ("good.png", screenshot_bytes())
    params = {
        "empty": {"message": "  "}, "csrf": {"message": "test"},
        "kind": {"message": "test", "kind": "other"},
        "invalid_image": {"files": [good, ("broken.png", b"not an image")]},
        "too_many": {"files": [good] * (MAX_FILES + 1)},
        "too_large": {"files": [good, ("large.png", b"x" * (MAX_FILE_BYTES + 1))]},
    }[problem]
    result = send(client, "" if problem == "csrf" else token, **params)
    assert result.status_code == status and result.json["error"]
    with sqlite3.connect(app.config["DATABASE"]) as db:
        assert db.execute("SELECT COUNT(*) FROM feedback_reports").fetchone() == (0,)
        assert db.execute("SELECT COUNT(*) FROM feedback_screenshots").fetchone() == (0,)


def test_daily_guest_limit_allows_retry_and_signed_in_reports(tmp_path):
    client = make_app(tmp_path).test_client()
    token = csrf(client.get("/login"))
    for _ in range(5):
        receipt = send(client, token, message="test")
        assert receipt.status_code == 201
    assert send(client, token, message="test", report_id=receipt.json["id"]).status_code == 200
    assert send(client, token, message="test").status_code == 429
    assert send(client, csrf(identify(client)), message="test").status_code == 201
