from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from anki.collection import Collection
from anki.decks import DeckId
from anki_papers_sync_worker.official import OfficialAnkiAdapter

pytestmark = pytest.mark.skipif(
    os.environ.get("RUN_ANKI_SYNC_INTEGRATION") != "1",
    reason="set RUN_ANKI_SYNC_INTEGRATION=1",
)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_port(port: int) -> None:
    for _ in range(50):
        with socket.socket() as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.1)
    raise RuntimeError("sync server did not start")


def add_basic_note(collection: Collection, front: str, back: str):
    note = collection.new_note(collection.models.by_name("Basic"))
    note["Front"] = front
    note["Back"] = back
    collection.add_note(note, DeckId(1))
    return note


def full_upload_fixture(collection: Collection, auth) -> None:
    output = collection.sync_collection(auth, sync_media=False)
    assert output.required == output.FULL_UPLOAD
    collection.close_for_full_sync()
    collection.full_upload_or_download(auth=auth, server_usn=None, upload=True)
    collection.reopen(after_full_sync=True)


@pytest.fixture
def sync_endpoint(tmp_path: Path):
    port = free_port()
    endpoint = f"http://127.0.0.1:{port}/"
    environment = {
        **os.environ,
        "SYNC_USER1": "worker-user:worker-password",
        "SYNC_BASE": str(tmp_path / "server"),
        "SYNC_HOST": "127.0.0.1",
        "SYNC_PORT": str(port),
    }
    server = subprocess.Popen(
        [sys.executable, "-m", "anki.syncserver"],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        wait_for_port(port)
        yield endpoint
    finally:
        server.terminate()
        server.wait(timeout=10)


def test_official_disposable_sync_server_preserves_personal_cards(tmp_path: Path, sync_endpoint) -> None:
    endpoint = sync_endpoint
    desktop_path = tmp_path / "desktop.anki2"
    desktop = Collection(str(desktop_path))
    personal = add_basic_note(desktop, "personal front", "personal back")
    personal_card = personal.cards()[0]
    personal_state = (personal.id, personal_card.id, personal_card.due, personal_card.ivl)
    auth = desktop.sync_login("worker-user", "worker-password", endpoint=endpoint)
    full_upload_fixture(desktop, auth)
    desktop.close()

    cards = [
        {
            "id": "context-1",
            "target": "robust",
            "sentence": "A robust result.",
            "replacement": "надёжный",
            "translations": ["надёжный", "стойкий"],
            "alternatives": ["strong", "durable"],
            "document_name": "paper.pdf",
            "page": 1,
        },
        {
            "id": "context-2",
            "target": "robust",
            "sentence": "A robust implementation.",
            "replacement": "надёжная",
            "translations": ["надёжная", "стойкая"],
            "alternatives": ["strong", "durable"],
            "document_name": "paper.pdf",
            "page": 2,
        },
    ]
    adapter = OfficialAnkiAdapter(endpoint)
    mirror = tmp_path / "mirror.anki2"
    connected = adapter.connect(
        mirror, "worker-user", "worker-password", cards, []
    )
    assert connected.existing == 0
    assert connected.missing == 4
    first = adapter.sync(mirror, connected.hkey, 1, cards, connected.links)
    assert first.added == 4

    desktop = Collection(str(desktop_path))
    output = desktop.sync_collection(auth, sync_media=False)
    assert output.required == output.NO_CHANGES
    managed_id = desktop.find_notes(
        'tag:"anki_papers::context-1" tag:"direction::meaning"'
    )[0]
    edited_managed = desktop.get_note(managed_id)
    edited_managed["Front"] = "user edited managed note"
    desktop.update_note(edited_managed)
    add_basic_note(desktop, "created on another client", "must download first")
    output = desktop.sync_collection(auth, sync_media=False)
    assert output.required == output.NO_CHANGES
    desktop.close()

    second = adapter.sync(mirror, connected.hkey, 1, cards, first.links)
    assert second.added == 0
    mirrored = Collection(str(mirror))
    downloaded = mirrored.find_notes('"created on another client"')
    assert len(downloaded) == 1
    assert mirrored.get_note(downloaded[0])["Front"] == "created on another client"
    mirrored.close()

    desktop = Collection(str(desktop_path))
    output = desktop.sync_collection(auth, sync_media=False)
    assert output.required == output.NO_CHANGES
    personal_after = desktop.get_note(personal_state[0])
    card_after = desktop.get_card(personal_state[1])
    assert personal_after["Front"] == "personal front"
    assert personal_after["Back"] == "personal back"
    assert (card_after.due, card_after.ivl) == personal_state[2:]
    assert len(desktop.find_notes('tag:"anki_papers::*"')) == 4
    assert len(desktop.find_notes('tag:"anki_papers::context-1"')) == 2
    assert len(desktop.find_notes('tag:"anki_papers::context-2"')) == 2
    assert desktop.get_note(managed_id)["Front"] == "user edited managed note"
    # Delete one direction on a real second Anki client. The worker
    # must remember the deletion across incremental syncs and reconnects.
    desktop.remove_notes([managed_id])
    assert desktop.sync_collection(auth, sync_media=False).required == output.NO_CHANGES
    desktop.close()
    deleted = adapter.sync(mirror, connected.hkey, 1, cards, second.links)
    tombstone = next(link for link in deleted.links if link["note_id"] == managed_id)
    assert tombstone["deleted_at"] and deleted.added == 0
    fresh_mirror = tmp_path / "new-connection.anki2"
    preview = adapter.connect(fresh_mirror, "worker-user", "worker-password", cards, deleted.links)
    assert preview.missing == 0 and preview.existing == 3
    again = adapter.sync(fresh_mirror, preview.hkey, 1, cards, deleted.links)
    assert again.added == 0
    desktop = Collection(str(desktop_path))
    desktop.sync_collection(auth, sync_media=False)
    assert desktop.find_notes('tag:"anki_papers::context-1" tag:"direction::meaning"') == []
    desktop.close()


def test_website_deletions_reach_another_anki_client(tmp_path, sync_endpoint, monkeypatch):
    import sqlite3
    from contextlib import closing

    from anki_papers_sync_worker.note_matching import semantic_contexts
    from anki_papers_sync_worker.worker import SyncWorker
    from support_webapp import csrf, identify, install_fake_enrichment, make_app
    from test_webapp_highlight_identity import mark, upload
    from test_sync_worker import KEY, PASSWORD

    install_fake_enrichment(monkeypatch)
    app = make_app(tmp_path, ANKIWEB_ALLOWED_USERS='*', ANKI_CREDENTIAL_KEYS={1: KEY})
    client = app.test_client()
    token = csrf(identify(client))
    for filename in ('one.pdf', 'two.pdf'):
        upload(client, token, filename)
    db_path = tmp_path / 'app.sqlite3'
    with closing(sqlite3.connect(db_path)) as db:
        doc_a, doc_b = [row[0] for row in db.execute('SELECT id FROM documents ORDER BY name')]
    first = mark(client, doc_a, 0, sentence='One robust result.')
    last = mark(client, doc_b, 0, sentence='Another robust result.')
    adapter = OfficialAnkiAdapter(sync_endpoint)
    worker = SyncWorker(db_path, tmp_path, keys={1: KEY}, adapter=adapter)
    with closing(worker.connect_database()) as db:
        uid = db.execute('SELECT id FROM users').fetchone()[0]
        [site_card] = worker._cards(db, uid)
    cloud = {**site_card, 'id': 'old-collection-id'}
    desktop_path = tmp_path / 'reviewer.anki2'
    with closing(Collection(str(desktop_path))) as desktop:
        personal = add_basic_note(desktop, 'My separate note', 'Outside the site')
        notes = [adapter._add_note(desktop, cloud, side, 1) for side in ('meaning','recall')]
        for note in notes:
            card = note.cards()[0]
            card.type, card.queue, card.ivl, card.due, card.reps = 2, 2, 15, 30, 4
            desktop.update_card(card)
        auth = desktop.sync_login('worker-user','worker-password',endpoint=sync_endpoint)
        full_upload_fixture(desktop, auth)
        schedules = desktop.db.all('SELECT id,nid,type,queue,ivl,due,reps FROM cards ORDER BY id')

    client.post('/settings/anki/connect', data={
        'csrf_token': token, 'site_password': PASSWORD,
        'ankiweb_id': 'worker-user', 'ankiweb_password': 'worker-password',
    })
    assert worker.run_once()
    client.post('/settings/anki/deck',data={'csrf_token':token, 'deck_id':'1'})
    assert worker.run_once()

    for document, highlight in ((doc_a, first),(doc_b, last)):
        response = client.delete(f'/api/article/{document}/highlights/{highlight}',
                                 headers={'X-CSRF-Token': token})
        assert response.status_code == 200
        assert worker.run_once()  # No delayed/manual job is needed.
        with closing(worker.connect_database()) as db:
            assert db.execute('SELECT count(*) FROM anki_site_deletions').fetchone()[0] == 0
            assert db.execute('SELECT state FROM sync_jobs ORDER BY created_at DESC LIMIT 1').fetchone()[0] == 'succeeded'
        with closing(Collection(str(desktop_path))) as desktop:
            desktop.sync_collection(auth, sync_media=False)
            if highlight == first:
                assert desktop.db.all('SELECT id,nid,type,queue,ivl,due,reps FROM cards ORDER BY id') == schedules
                for original in notes:
                    note = desktop.get_note(original.id)
                    assert note.guid == original.guid
                    for field in note.fields:
                        assert [item['front'] for item in semantic_contexts(field)] == ['Another <b>robust</b> result.']
            else:
                assert desktop.note_count() == 1
                assert desktop.get_note(personal.id).fields == personal.fields
