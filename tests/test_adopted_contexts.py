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


def test_review_revises_owned_fields_and_examples_in_existing_recovered_notes(tmp_path):
    from anki_papers_sync_worker.semantic_payload import payload

    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        original, site = semantic("recovered"), semantic("site")
        old = context("old", "The verdict is fair.")
        unrelated = context("wrong", "We met at the fair.")
        original["contexts"] = [unrelated, old]
        accepted = context("h1", old["sentence"])
        absent = context("h2", "That decision looks fair.")
        site["contexts"] = [accepted, absent]
        notes = {}
        annotation = "<div>My own example &amp; pronunciation.</div>"
        for direction in ("meaning", "recall"):
            note = OfficialAnkiAdapter._add_note(col, original, direction, 1)
            note.fields[1] += annotation
            col.update_note(note)
            notes[direction] = note
        links, _, _ = run(col, [site])
        schedule_sql = "SELECT id,nid,did,due,reps,ivl FROM cards ORDER BY id"
        schedule = col.db.all(schedule_sql)

        site.update(translations=["беспристрастный"], sense_explanation_ru="Все стороны судят по одним правилам.",
                    review_exclusions=[{**unrelated, "pending_review": True}])
        accepted.update(reviewed=True, replacement="справедлив")
        absent.update(reviewed=True, replacement="справедливым")
        site["contexts"].append({**context("p", "Is that price fair?"), "pending_review": True})
        links, existing, missing = run(col, [site], links)
        assert (existing, missing) == (2, 0)
        for direction, before in notes.items():
            note = col.get_note(before.id)
            assert (note.guid, note.tags) == (before.guid, before.tags)
            assert note.fields[1].endswith(annotation)
            assert ("Все стороны судят по одним правилам." in note.fields[1]) == (direction == "meaning")
            if direction == "meaning":
                assert "<b>беспристрастный</b>" in note.fields[1]
                assert ">just<" not in note.fields[1]
            for i, field in enumerate(note.fields):
                block = payload(field, direction, answer=bool(i))
                assert [e["front"] for e in block.contexts] == [
                    "The verdict is <b>fair</b>.", "That decision looks <b>fair</b>."
                ]
                assert [e["recall"] for e in block.contexts] == [
                    "The verdict is <b>справедлив</b>.", "That decision looks <b>справедливым</b>."
                ]
                assert block.fallback(block.contexts[0]) in field[block.body_start:]
        assert col.db.all(schedule_sql) == schedule
        first = {s: col.get_note(n.id).fields for s, n in notes.items()}
        run(col, [site], links)
        assert first == {s: col.get_note(n.id).fields for s, n in notes.items()}


def test_review_reconciles_different_historical_russian_cues_but_preserves_other_edits(tmp_path):
    from anki_papers_sync_worker.semantic_payload import payload
    from anki_papers_sync_worker.rendering import _card_sides

    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        for direction in ("meaning", "recall"):
            remote, site = semantic("old-" + direction), semantic("site-" + direction)
            approved = {**context("h", "A fair verdict."), "replacement": "справедливый", "reviewed": True}
            site.update(contexts=[approved], sense_explanation_ru="Беспристрастно учитывает обе стороны.")
            remote["contexts"] = [dict(approved, replacement="справедиливый")]
            note = OfficialAnkiAdapter._add_note(col, remote, direction, 1)
            # On one note the previous blocks differ only in their old hints.
            # The other has an unrelated personal annotation inside the example.
            remote["contexts"][0]["replacement"] = "честный"
            if direction == "meaning":
                remote["contexts"][0]["valid_substitutes_en"] = ["personal hint"]
            else:
                note.fields[0] = note.fields[0].replace("<b>справедиливый</b>", "<b>честный</b>")
            note.fields[1] = _card_sides(remote, direction)[1]
            col.update_note(note)
            previous = dict(site_card_id=site["id"], direction=direction, note_guid=note.guid, note_id=note.id)
            links, _, _ = run(col, [site], [previous], add=False)
            run(col, [site], links)
            actual = col.get_note(note.id)
            if direction == "recall":
                front = payload(actual.fields[0], direction).contexts
                back = payload(actual.fields[1], direction, answer=True).contexts
                assert front == back
                assert front[0]["recall"] == "A <b>справедливый</b> verdict."
                assert "A <b>справедливый</b> verdict.</div>" in actual.fields[0]
            else:
                assert actual.fields == note.fields


def test_review_targets_standalone_word_and_keeps_the_readers_later_occurrence():
    from anki_papers_sync_worker.reviewed_notes import reviewed_examples
    from anki_papers_sync_worker.rendering import _replace_target
    from articles_to_anki.cards.rendering import emphasize_target

    text = "Base is used, as we found it faster."
    marked = {"front": "B<b>as</b>e is used, as we found it faster.",
              "recall": "B<b>как</b>e is used, as we found it faster.<br>My hint.",
              "answer": "as", "source": "reader"}
    source = {"id": "a", "target": "as", "sentence": text, "replacement": "поскольку", "reviewed": True}
    fixed, = reviewed_examples([marked], {"a": source})
    assert fixed["front"] == emphasize_target(text, "as", "as") == _replace_target(text, "as", "as")
    assert fixed["front"] == "Base is used, <b>as</b> we found it faster."
    assert fixed["recall"] == "Base is used, <b>поскольку</b> we found it faster.<br>My hint."

    # Correct second occurrence in the markup conveys the original selection.
    marked.update(front="As before, <b>as</b> we expected.", recall="As before, <b>как</b> we expected.")
    source.update(sentence="As before, as we expected.", replacement="как и")
    fixed, = reviewed_examples([marked], {"a": source})
    assert fixed["front"] == marked["front"]
    assert fixed["recall"] == "As before, <b>как и</b> we expected."
