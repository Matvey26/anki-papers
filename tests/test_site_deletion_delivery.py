"""Run the production deletion sync against disposable Anki collections."""
from contextlib import closing
from types import SimpleNamespace

import pytest
from anki.collection import Collection
from anki_papers_sync_worker.errors import RetryableSyncError
from anki_papers_sync_worker.official import OfficialAnkiAdapter
from anki_papers_sync_worker.site_deletions import SiteDeletion
from test_adopted_contexts import context
from test_note_adoption import semantic


@pytest.fixture
def adapter(monkeypatch):
    adapter = OfficialAnkiAdapter()
    monkeypatch.setattr(adapter, "_normal_or_download", lambda *_: False)
    monkeypatch.setattr(Collection, "sync_status", lambda *_: SimpleNamespace(required=0, NO_CHANGES=0))
    return adapter


def _pair(col, card):
    return {side: OfficialAnkiAdapter._add_note(col, card, side, 1) for side in ("meaning", "recall")}


def _event(card, pair=None, *, last=True, contexts=None):
    return SiteDeletion(1, card["id"], last, contexts or card["contexts"],
                        {side: note.guid for side, note in (pair or {}).items()})


def _schedules(col):
    return col.db.all("SELECT id,nid,did,due,ivl,reps,type,queue FROM cards ORDER BY id")


def test_last_selection_removes_both_guid_links_even_after_move_and_manual_edit(tmp_path, adapter):
    path = tmp_path / "collection.anki2"
    card = semantic("new-site-id")
    with closing(Collection(str(path))) as col:
        pair = _pair(col, {**card, "id": "original-cloud-id"})
        event = _event(card, pair)
        personal = OfficialAnkiAdapter._add_note(col, semantic("unrelated-same-word"), "meaning", 1)
        moved = col.decks.id("Other deck")
        for note in pair.values():
            note.fields = ["Entirely personal front", "Edited answer"]
            note.tags = ["my::new::tag"]
            col.update_note(note)
            col.set_deck([c.id for c in note.cards()], moved)
    for _ in range(2):
        result = adapter.sync(path, "test", 1, [], [], deletions=[event])
        assert result.added == 0
        with closing(Collection(str(path))) as col:
            assert col.db.list("SELECT guid FROM notes") == [personal.guid]
            assert col.card_count() == 1


def test_unknown_initial_link_only_deletes_exact_owned_note_and_never_a_rebuild(tmp_path, adapter):
    path = tmp_path / "collection.anki2"
    owned = semantic("lost-initial-commit")
    rebuilt = semantic("independent-rebuild")
    with closing(Collection(str(path))) as col:
        pair = _pair(col, owned)
        # An unrecorded GUID by itself does not justify deleting a personal note.
        personal = pair["recall"]
        personal.tags = ["My::Archive"]
        col.update_note(personal)
        protected = OfficialAnkiAdapter._add_note(col, rebuilt, "meaning", 1)
        protected.tags.append("rebuild")
        col.update_note(protected)
        events = [_event(owned), _event(rebuilt, {"meaning": protected})]
    assert adapter.sync(path, "test", 1, [], [], deletions=events).added == 0
    with closing(Collection(str(path))) as col:
        assert set(col.db.list("SELECT guid FROM notes")) == {personal.guid, protected.guid}


def test_rehighlight_before_delivery_reuses_cards_and_reviews_with_only_new_example(tmp_path, adapter):
    path = tmp_path / "collection.anki2"
    old = semantic("old-site-key")
    old["contexts"] = [context("before", "The previous fair decision.")]
    new = {**old, "id": "new-site-key", "sentence": "A new fair trial.",
           "contexts": [context("new", "A new fair trial.")]}
    with closing(Collection(str(path))) as col:
        pair = _pair(col, old)
        event = _event(old, pair)
        col.db.execute("UPDATE cards SET type=2,queue=2,due=438,ivl=22,reps=7")
        schedule = _schedules(col)
    links = []
    for _ in range(2):
        result = adapter.sync(path, "test", 1, [new], links, deletions=[event])
        assert result.added == 0
        links = result.links
        assert {l["note_guid"] for l in links} == {n.guid for n in pair.values()}
        assert {l["site_card_id"] for l in links} == {new["id"]}
        with closing(Collection(str(path))) as col:
            assert _schedules(col) == schedule
            for n in pair.values():
                assert all("The previous" not in f and "trial" in f for f in col.get_note(n.id).fields[:2])


def test_remote_edit_that_reinstates_a_removed_example_requires_retry(tmp_path, adapter, monkeypatch):
    path = tmp_path / "collection.anki2"
    original = semantic("word")
    old, keep = context("old", "A previous fair trial."), context("keep", "A second fair decision.")
    original["contexts"] = [old, keep]
    with closing(Collection(str(path))) as col:
        pair = _pair(col, original)
        event = _event(original, pair, last=False, contexts=[old])
        previous = list(pair["meaning"].fields)
        links, _, _ = adapter._reconcile(col, [original], add=False, deck_id=1, known_links=[])
    calls = 0
    def receive_concurrent_edit(col, auth):
        nonlocal calls
        calls += 1
        if calls == 2:
            note = col.get_note(pair["meaning"].id)
            note.fields = previous
            col.update_note(note)
        return False
    monkeypatch.setattr(adapter, "_normal_or_download", receive_concurrent_edit)
    with pytest.raises(RetryableSyncError, match="remote_changed_during_deletion"):
        adapter.sync(path, "test", 1, [{**original, "contexts": [keep]}], links, deletions=[event])
