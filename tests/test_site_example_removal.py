"""Withdrawing a PDF example edits each side in place, preserving reviews."""
from contextlib import closing

from anki.collection import Collection
from anki.decks import DeckId
import pytest

from anki_papers_sync_worker.note_matching import semantic_contexts
from anki_papers_sync_worker.official import OfficialAnkiAdapter
from anki_papers_sync_worker.removed_contexts import remaining_example_edits
from test_adopted_contexts import context
from test_note_adoption import run, semantic


@pytest.mark.parametrize("recovered", [True, False])
def test_remove_one_example_from_both_sides_preserving_html_and_reviews(tmp_path, recovered):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        site = semantic("local")
        old = context("h1", "The original fair verdict.")
        keep = context("h2", "A fair comparison survives.")
        site["contexts"] = [old, keep]
        if recovered:
            remote = {**site, "id": "pre-reinstallation",
                      "contexts": [old, keep, context("personal", "My fair example.")]}
            for side in ("meaning", "recall"):
                OfficialAnkiAdapter._add_note(col, remote, side, 1)
        links, _, _ = run(col, [site])
        col.db.execute("UPDATE cards SET type=2,queue=2,due=125,ivl=24,reps=17")
        def schedules():
            return col.db.all("SELECT id,nid,type,queue,due,ivl,reps FROM cards ORDER BY id")
        before = schedules()
        for link in links:
            note = col.get_note(link["note_id"])
            note.fields[1] = "My header" + note.fields[1] + "<div>My personal note</div>"
            col.update_note(note)
        site["removed_contexts"] = [old]
        site["contexts"] = [keep]
        preview, _, _ = run(col, [site], links, add=False)
        for link in links:
            assert "original" in col.get_note(link["note_id"]).fields[0]
        links, _, _ = run(col, [site], preview)
        for link in links:
            note = col.get_note(link["note_id"])
            assert all("original" not in field for field in note.fields[:2])
            assert all("comparison" in field for field in note.fields[:2])
            assert note.fields[1].startswith("My header") and note.fields[1].endswith("<div>My personal note</div>")
            assert note.guid == link["note_guid"]
            examples = [entry["front"] for entry in semantic_contexts(note.fields[0])]
            assert examples == ["A <b>fair</b> comparison survives."] + (
                ["My <b>fair</b> example."] if recovered else []
            )
            assert remaining_example_edits(note, site, link["direction"]) == {}
        run(col, [site], links)
        assert before == schedules()


@pytest.mark.parametrize("source_change", ["clipped", "wider_selection"])
def test_recovered_clipped_excerpt_or_wider_selection_is_removed(tmp_path, source_change):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        old = context("one", "The beginning of our fairly lengthy and detailed fair example survives clipping here at the end.")
        selected = {**old, "sentence": old["sentence"][7:-5]} if source_change == "clipped" else {
            **old, "target": "fair example"
        }
        keep = context("two", "A distinct fair agreement.")
        site = {**semantic("site"), "contexts": [selected, keep]}
        remote = {**site, "id": "remote", "contexts": [old]}
        meaning = OfficialAnkiAdapter._add_note(col, remote, "meaning", 1)
        recall = OfficialAnkiAdapter._add_note(col, remote, "recall", 1)
        links, _, _ = run(col, [site])
        assert len(links) == 2
        site["removed_contexts"] = [selected]
        site["contexts"] = [keep]
        run(col, [site], links)
        for note in (meaning, recall):
            updated = col.get_note(note.id)
            assert all("lengthy" not in field for field in updated.fields[:2])
            assert all("agreement" in field for field in updated.fields[:2])


def test_shared_occurrence_protects_example_and_unrelated_personal_html(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        old = context("h1", "A fair vote.")
        keep = {**old, "id": "other-article"}
        remote = {**semantic("remote"), "contexts": [old]}
        note = OfficialAnkiAdapter._add_note(col, remote, "meaning", 1)
        site = {**remote, "id": "site", "contexts": [keep], "removed_contexts": [old]}
        assert remaining_example_edits(note, site, "meaning") == {}
        plain = col.new_note(col.models.by_name("Basic"))
        plain.fields = ["fair", "справедливый"]
        col.add_note(plain, DeckId(1))
        second = context("h2", "A fair comparison survives.")
        site["contexts"] = [second]
        assert remaining_example_edits(plain, site, "meaning") == {}
        plain.fields[0] = "A fair vote."
        assert remaining_example_edits(plain, site, "meaning") == {0: second["sentence"]}
        plain.fields[0] = "A справедливый vote."
        assert remaining_example_edits(plain, site, "recall") == {0: "A справедливый comparison survives."}


def test_review_replaces_rejected_ocr_excerpt_with_verified_clean_version(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        keep = context("h", "We considered several different options before making a fair choice for everyone involved in this case.")
        ocr = {**keep, "id": "ocr", "sentence": "16 " + keep["sentence"]}
        remote = {**semantic("cloud"), "contexts": [ocr]}
        note = OfficialAnkiAdapter._add_note(col, remote, "recall", 1)
        site = {**semantic("site"), "contexts": [keep], "review_exclusions": [ocr]}
        patches = remaining_example_edits(note, site, "recall")
        assert set(patches) == {0, 1}
        for field in patches.values():
            assert "16 We considered" not in field
            assert len(semantic_contexts(field)) == 1
            assert semantic_contexts(field)[0]["front"].startswith("We considered")
