import io
import sqlite3

import pytest
from pypdf import PdfWriter

from support_webapp import csrf, identify, make_app, pdf_bytes


JSON = {"Accept": "application/json"}


def test_pdf_upload_progress_form_and_confirmation(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    dashboard = identify(client)
    assert "script-src 'self'" in dashboard.headers["Content-Security-Policy"]
    assert "onchange=" not in dashboard.text
    assert 'id="upload-progress"' in dashboard.text
    assert 'type="submit">Загрузить' in dashboard.text
    response = client.post("/upload/pdf", headers=JSON, data={
        "csrf_token": csrf(dashboard), "file": (pdf_bytes(), "sample.pdf"),
    })
    assert response.status_code == 201
    library = client.get(response.json["redirect_url"])
    assert "Статья загружена." in library.text and "sample.pdf" in library.text


@pytest.mark.parametrize("kind, status, message", [
    ("missing", 422, "Выберите файл"),
    ("corrupt", 422, "прочитать PDF"),
    ("encrypted", 422, "паролем"),
    ("request-too-large", 413, "МБ"),
    ("file-too-large", 413, "МБ"),
    ("csrf", 400, "Обновите страницу"),
])
def test_pdf_upload_errors_reach_form_without_leaving_documents(tmp_path, monkeypatch, kind, status, message):
    from articles_to_anki.web import uploads

    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf(identify(client))
    data = {"csrf_token": token}
    if kind == "corrupt":
        data["file"] = (io.BytesIO(b"%PDF-1.7 truncated"), "broken.pdf")
    elif kind == "encrypted":
        writer = PdfWriter()
        writer.add_blank_page(width=200, height=200)
        writer.encrypt("secret")
        stream = io.BytesIO()
        writer.write(stream)
        stream.seek(0)
        data["file"] = (stream, "locked.pdf")
    elif kind != "missing":
        data["file"] = (pdf_bytes(), "sample.pdf")
        if kind == "request-too-large":
            app.config["MAX_CONTENT_LENGTH"] = 200
        elif kind == "file-too-large":
            monkeypatch.setattr(uploads, "PDF_SIZE_LIMIT", 200)
        else:
            data["csrf_token"] = "expired"

    response = client.post("/upload/pdf", data=data, headers=JSON)
    assert response.status_code == status
    assert message in response.json["error"]
    with sqlite3.connect(app.config["DATABASE"]) as db:
        assert db.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
    assert not list((tmp_path / "uploads").rglob("*.pdf"))
