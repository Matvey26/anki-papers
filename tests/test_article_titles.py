import sqlite3
from contextlib import closing

from support_webapp import csrf, identify, install_fake_enrichment, make_app, pdf_bytes
from test_webapp_highlight_identity import mark


def test_rename_preserves_uploaded_pdf_reading_position_and_related_words(tmp_path, monkeypatch):
    install_fake_enrichment(monkeypatch)
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf(identify(client))
    client.post('/upload/pdf', data={'csrf_token': token, 'file': (pdf_bytes(2), 'original.pdf')})
    with closing(sqlite3.connect(app.config['DATABASE'])) as db:
        doc = db.execute('SELECT id FROM documents').fetchone()[0]
    mark(client, doc, 0)
    client.post(f'/api/article/{doc}/progress', json={'page': 2}, headers={'X-CSRF-Token': token})
    download = client.get(f'/file/pdf/{doc}').data
    path = f'/article/{doc}/rename'
    title = 'Сети 2.1 / A&B'
    saved = client.post(path, data={'csrf_token': token, 'name': f'  {title}  '}, follow_redirects=True)
    assert saved.status_code == 200
    assert 'Сети 2.1 / A&amp;B · стр.' in saved.text
    assert 'Название статьи сохранено' in saved.text
    for value in ('   ', 'a\nb', 'x' * 256):
        assert 'Введите название' in client.post(path, data={'csrf_token': token, 'name': value}, follow_redirects=True).text
    other = app.test_client()
    other_token = csrf(identify(other, 'second_reader'))
    assert other.post(path, data={'csrf_token': other_token, 'name': 'Not mine'}).status_code == 404
    assert client.post(path, data={'name': 'Missing CSRF'}).status_code == 400
    reader = client.get(f'/article/{doc}')
    assert '<title>Сети 2.1 / A&amp;B — Anki Papers</title>' in reader.text
    assert 'data-initial-page="2"' in reader.text
    assert client.get(f'/file/pdf/{doc}').data == download
    with closing(sqlite3.connect(app.config['DATABASE'])) as db:
        assert db.execute('SELECT name, title, last_page FROM documents').fetchone() == ('original.pdf', title, 2)
        assert db.execute('SELECT count(*) FROM card_highlights').fetchone()[0] == 1


def test_reader_opens_during_background_write_then_can_save_progress(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf(identify(client))
    client.post('/upload/pdf', data={'csrf_token': token, 'file': (pdf_bytes(2), 'locked.pdf')})
    with closing(sqlite3.connect(app.config['DATABASE'])) as writer:
        doc = writer.execute('SELECT id FROM documents').fetchone()[0]
        writer.execute('BEGIN IMMEDIATE')
        reader = client.get(f'/article/{doc}')
        assert reader.status_code == 200 and 'pdf-workspace' in reader.text
        assert client.get(f'/file/pdf/{doc}').data.startswith(b'%PDF-')
        writer.rollback()
        response = client.post(f'/api/article/{doc}/progress', json={'page': 2}, headers={'X-CSRF-Token': token})
        assert response.json == {'page': 2}
        page, opened = writer.execute('SELECT last_page,last_opened_at FROM documents WHERE id=?', (doc,)).fetchone()
        assert page == 2 and opened
