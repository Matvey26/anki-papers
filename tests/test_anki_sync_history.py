import sqlite3

from anki_papers_sync_worker.history import known_links, store_links
from articles_to_anki.storage.anki_history import account_key, migrate_anki_history
from test_sync_worker import KEY, PASSWORD, csrf, insert_card, make_connected_web_state


def test_deletion_survives_disconnect_reconnect_and_is_scoped_to_anki_login(tmp_path):
    _, client, _, _ = make_connected_web_state(tmp_path)
    cid = insert_card(tmp_path / "app.sqlite3")
    with sqlite3.connect(tmp_path / "app.sqlite3") as db:
        db.row_factory = sqlite3.Row
        uid, scope = db.execute("SELECT user_id,account_key FROM anki_accounts").fetchone()
        link = dict(site_card_id=cid,direction="meaning",note_id=12,note_guid="qwerty",field_hash="digest",context_ids_json='["example"]')
        store_links(db, uid, scope, [link], "one")
        store_links(db, uid, scope, [{**link, "deleted": True}], "two")
        # A replay of an older successful job must never revive the link.
        store_links(db, uid, scope, [link], "three")
        assert not db.execute("SELECT * FROM anki_note_links").fetchall()
    client.post("/settings/anki/disconnect", data={"csrf_token": csrf(client.get("/settings"))})
    for login in ("another@example.com", "ANKI@EXAMPLE.COM"):
        client.post("/settings/anki/connect", data=dict(csrf_token=csrf(client.get("/settings")),
                    site_password=PASSWORD,ankiweb_id=login,ankiweb_password="test-password"))
        with sqlite3.connect(tmp_path / "app.sqlite3") as db:
            db.row_factory = sqlite3.Row
            active = db.execute("SELECT account_key FROM anki_accounts").fetchone()[0]
            found = known_links(db,uid,active)
            if login.startswith("another"):
                assert active != scope and not found
            else:
                assert active == scope and found == [{**link, "deleted_at": "two"}]


def test_existing_links_migrate_before_the_first_worker_job(tmp_path):
    make_connected_web_state(tmp_path)
    cid = insert_card(tmp_path / "app.sqlite3")
    with sqlite3.connect(tmp_path / "app.sqlite3") as db:
        db.row_factory = sqlite3.Row
        uid = db.execute("SELECT user_id FROM anki_accounts").fetchone()[0]
        db.execute("UPDATE anki_accounts SET account_key=NULL")
        db.execute("INSERT INTO anki_note_links VALUES(?,?, 'recall', 17,'g','today')", (uid,cid))
        migrate_anki_history(db,{1:KEY})
        migrate_anki_history(db,{1:KEY})
        history = known_links(db,uid,account_key(uid,"anki@example.com"))
        assert [(r["note_id"],r["direction"],r["deleted_at"]) for r in history] == [(17,"recall",None)]


def test_full_and_incremental_download_respect_interleaved_remote_deletion(tmp_path, monkeypatch):
    from anki.collection import Collection
    from anki_papers_sync_worker.official import OfficialAnkiAdapter
    from types import SimpleNamespace

    card = dict(id="word-id", target="reliable", sentence="A reliable test.",
                replacement="надёжный", translations=["надёжный"], alternatives=[])
    monkeypatch.setattr(Collection, "sync_status", lambda *_: SimpleNamespace(required=0, NO_CHANGES=0))
    for full in (False, True):
        path = tmp_path / f"race-{full}.anki2"
        adapter = OfficialAnkiAdapter()
        col = Collection(str(path))
        # These managed notes already exist on the cloud but no local history
        # has been recorded yet; they are discovered on the first pull.
        note = adapter._add_note(col, card, "meaning", 1)
        partner = adapter._add_note(col, card, "recall", 1)
        col.close()
        calls = []
        def concurrent_sync(collection, auth):
            calls.append(None)
            if len(calls) == 2:
                collection.remove_notes([note.id])
                return full
            return False
        monkeypatch.setattr(adapter, "_normal_or_download", concurrent_sync)
        result = adapter.sync(path,"test-key",1,[card],[])
        assert result.added == 0
        links = {x["direction"]:x for x in result.links}
        assert links["meaning"]["note_guid"] == note.guid and links["meaning"]["deleted_at"]
        assert links["recall"]["note_guid"] == partner.guid and not links["recall"]["deleted_at"]
        again = adapter.sync(path,"test-key",1,[card],result.links)
        assert again.added == 0
        check = Collection(str(path))
        assert check.find_notes('tag:"anki_papers::word-id"') == [partner.id]
        check.close()


def test_missing_key_and_corrupt_legacy_login_leave_web_database_available(tmp_path):
    app, _, _, _ = make_connected_web_state(tmp_path)
    from articles_to_anki.storage.schema import init_database
    for nonce, keys in ((b"wrong-nonce-size", {}), (b"bad", {1:KEY}),
                        (b"valid-length", {1:KEY})):
        with sqlite3.connect(tmp_path / "app.sqlite3") as db:
            db.execute("UPDATE anki_accounts SET account_key=NULL")
            db.execute("UPDATE user_credentials SET ankiweb_id_nonce=?, ankiweb_id_ciphertext=?",
                       (nonce,b"corrupt"))
        app.config["ANKI_CREDENTIAL_KEYS"] = keys
        init_database(app)
        with sqlite3.connect(tmp_path / "app.sqlite3") as db:
            assert db.execute("SELECT account_key FROM anki_accounts").fetchone()[0] is None
            assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1


def test_full_download_may_swap_numeric_note_ids_without_changing_guid(tmp_path):
    make_connected_web_state(tmp_path)
    cid = insert_card(tmp_path / "app.sqlite3")
    with sqlite3.connect(tmp_path / "app.sqlite3") as db:
        uid, scope = db.execute("SELECT user_id,account_key FROM anki_accounts").fetchone()
        first = dict(site_card_id=cid,direction="meaning",note_id=1,note_guid="left")
        second = dict(site_card_id=cid,direction="recall",note_id=2,note_guid="right")
        store_links(db,uid,scope,[first,second],"before")
        store_links(db,uid,scope,[{**first,"note_id":2},{**second,"note_id":1}],"after")
        assert sorted(db.execute("SELECT note_id,note_guid FROM anki_note_links"))==[(1,"right"),(2,"left")]


def test_reconnect_during_failed_sync_does_not_poison_new_account(tmp_path):
    from anki_papers_sync_worker.worker import SyncWorker
    from anki_papers_sync_worker.official import AuthenticationError
    from test_sync_worker import FakeAdapter
    _, client, _, _ = make_connected_web_state(tmp_path)

    class SwitchedDuringLogin(FakeAdapter):
        def connect(self,*args):
            client.post("/settings/anki/connect",data=dict(csrf_token=csrf(client.get("/settings")),
                        site_password=PASSWORD,ankiweb_id="new@example.org",ankiweb_password="new-password"))
            raise AuthenticationError("old-login-failed")

    worker = SyncWorker(tmp_path/"app.sqlite3",tmp_path,keys={1:KEY},adapter=SwitchedDuringLogin())
    assert worker.run_once()
    with sqlite3.connect(tmp_path/"app.sqlite3") as db:
        assert db.execute("SELECT state,auth_failures FROM user_credentials").fetchone()==("pending",0)
        assert db.execute("SELECT state FROM anki_accounts").fetchone()==("connecting",)
        assert db.execute("SELECT state FROM sync_jobs ORDER BY created_at").fetchall()==[("cancelled",),("queued",)]


def test_post_mirror_write_sql_failure_preserves_previous_decryptable_generation(tmp_path, monkeypatch):
    from anki_papers_sync_worker.worker import SyncWorker
    from test_sync_worker import FakeAdapter
    _, client, _, _ = make_connected_web_state(tmp_path)
    worker = SyncWorker(tmp_path/"app.sqlite3",tmp_path,keys={1:KEY},adapter=FakeAdapter())
    assert worker.run_once()
    with sqlite3.connect(tmp_path/"app.sqlite3") as db:
        old_path, old_nonce = db.execute("SELECT mirror_path,mirror_nonce FROM anki_accounts").fetchone()
    client.post("/settings/anki/deck", data=dict(csrf_token=csrf(client.get("/settings")),deck_id="42"))
    def fail_links(*args):
        assert len(list(worker.mirror_root.glob("*.enc"))) == 2
        raise sqlite3.OperationalError("simulated write failure")
    monkeypatch.setattr("anki_papers_sync_worker.worker.store_links",fail_links)
    assert worker.run_once()
    with sqlite3.connect(tmp_path/"app.sqlite3") as db:
        db.row_factory=sqlite3.Row
        account=db.execute("SELECT * FROM anki_accounts").fetchone()
        assert (account["mirror_path"],account["mirror_nonce"])==(old_path,old_nonce)
        dest=tmp_path/"decrypted.anki2"
        worker._restore_mirror(account,account["user_id"],dest)
        assert dest.read_bytes()==b"downloaded remote collection"
        assert [str(p) for p in worker.mirror_root.glob("*.enc")]==[old_path]
