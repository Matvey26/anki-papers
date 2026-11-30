from contextlib import closing
from pathlib import Path
import sqlite3

from anki.collection import Collection
from anki_papers_sync_worker.official import OfficialAnkiAdapter
from anki_papers_sync_worker.recovered import adopt_recovered_clusters, preview_adopted
from anki_papers_sync_worker.state import SyncState

from support_webapp import identify, make_app


def test_connect_recovers_one_remote_word_with_two_pdf_highlights_and_keeps_evidence(tmp_path: Path):
    app = make_app(tmp_path)
    identify(app.test_client(), "restored")
    snapshot = tmp_path / "mirror.anki2"
    sentences = [
        "A fair comparison depends on the original data.",
        "In each individual group a fair score depends on matching observations.",
    ]
    with closing(Collection(str(snapshot))) as collection:
        remote = dict(id="old-key", semantic=True, target="fair", lemma="fair",
                      translations=["честный"], sense_definition_en="equitable",
                      contexts=[dict(sentence=s, target="fair", replacement="честный",
                                     source="reader") for s in sentences])
        for direction in ("meaning", "recall"):
            OfficialAnkiAdapter._add_note(collection, remote, direction, 1)
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        uid = db.execute("SELECT id FROM users WHERE username='restored'").fetchone()[0]
        for i, s in enumerate(sentences):
            did, cid, hid = f"doc{i}", f"legacy{i}", f"highlight{i}"
            db.execute("""INSERT INTO documents(id, user_id, kind, name, stored_path, size, created_at)
                       VALUES (?, ?, 'pdf','example.pdf', '/example.pdf', 1,'now')""", (did, uid))
            vals = (uid, did, s)
            db.execute("""INSERT INTO highlights(id,user_id,document_id,sentence,target,page,rects_json,
                          translations_json,replacement,status,created_at,updated_at)
                       VALUES(?,?,?,?, 'fair',1,'[]','["честный"]','честный','ready','now','now')""",
                       (hid, *vals))
            db.execute("""INSERT INTO cards(id,user_id,document_id,sentence,target,target_normalized,page,
                          translations_json,replacement,alternatives_json,created_at)
                       VALUES(?,?,?,?,'fair','fair',1,'["честный"]','честный','[]','now')""",
                       (cid, *vals))
            db.execute("INSERT INTO card_highlights VALUES (?,?)",(cid,hid))
        assert adopt_recovered_clusters(db, uid, snapshot, [])
        cards = SyncState._cards(db, uid)
        assert len(cards) == 1
        assert cards[0]["sense_definition_en"] == "equitable"
        links, existing, missing = preview_adopted(OfficialAnkiAdapter(), snapshot, cards, [])
        assert (len(links), existing, missing) == (2, 2, 0)
        assert set(c["sentence"] for c in cards[0]["contexts"]) == set(sentences)
        assert db.execute("SELECT count(*) FROM card_highlights").fetchone()[0] == 2
        assert not adopt_recovered_clusters(db, uid, snapshot, links)
        db.commit()
    # Restarting the web service must not split a recovered vocabulary group.
    make_app(tmp_path)
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        assert db.execute("SELECT count(*) FROM cards").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM card_highlights").fetchone()[0] == 2
