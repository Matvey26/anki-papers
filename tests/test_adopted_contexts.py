import json
from contextlib import closing

from anki.collection import Collection
from anki_papers_sync_worker.note_matching import semantic_contexts
from anki_papers_sync_worker.official import OfficialAnkiAdapter

from test_note_adoption import run, semantic


def context(key, text):
    return dict(id=key, source="reader", target="fair", sentence=text, replacement="справедливый")


def test_new_context_appends_to_original_semantic_payload_preserving_current_html(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        cloud = semantic("old-key")
        cloud["contexts"] = [context("c0", "The verdict is fair."), context("c1", "Older fair example.")]
        site = semantic("site")
        site["contexts"] = [context("h1", "The verdict is fair.")]
        notes = [OfficialAnkiAdapter._add_note(col, cloud, side, 1) for side in ("meaning", "recall")]
        originals = {}
        for note in notes:
            note.fields[1] += "<div>My personal annotation</div>"
            col.update_note(note)
            originals[note.id] = list(note.fields)
        links, _, _ = run(col, [site])
        for note in notes:
            assert col.get_note(note.id).fields == originals[note.id]
        assert all(json.loads(link["context_ids_json"]) == ["h1"] for link in links)

        site["contexts"].append(context("h2", "A fair test."))
        preview, _, _ = run(col, [site], links, add=False)
        assert all(json.loads(link["context_ids_json"]) == ["h1"] for link in preview)
        links, _, _ = run(col, [site], preview)
        for original in notes:
            note = col.get_note(original.id)
            for index in (0, 1):
                before, after = semantic_contexts(originals[note.id][index]), semantic_contexts(note.fields[index])
                assert after[:-1] == before
                assert after[-1]["front"] == "A <b>fair</b> test."
            assert note.fields[1].endswith("<div>My personal annotation</div>")
            assert note.tags == original.tags and note.guid == original.guid
        first = [col.get_note(note.id).fields for note in notes]
        run(col, [site], links)
        assert [col.get_note(note.id).fields for note in notes] == first

        site["contexts"].append(context("h3", "Another fair test."))
        edited = col.get_note(notes[0].id)
        edited.fields[0] += "My edit"
        col.update_note(edited)
        run(col, [site], links)
        assert col.get_note(edited.id).fields == edited.fields
        assert len(semantic_contexts(col.get_note(notes[1].id).fields[0])) == 4


def test_invalid_back_payload_is_never_partially_mutated(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        cloud, site = semantic("cloud"), semantic("site")
        site["contexts"] = [context("h1","The verdict is fair.")]
        note = OfficialAnkiAdapter._add_note(col, cloud, "meaning", 1)
        note.fields[1] = "My custom back"
        col.update_note(note)
        links, _, _ = run(col, [site])
        assert links[0]["context_ids_json"] is None
        site["contexts"].append(context("h2", "New fair sentence."))
        run(col, [site], links)
        assert col.get_note(note.id).fields == note.fields
