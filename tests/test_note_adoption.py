from contextlib import closing

from anki.collection import Collection
from anki.decks import DeckId
from anki_papers_sync_worker.official import OfficialAnkiAdapter


def site_card(key, target="fair", translation="справедливый", sentence="The verdict is fair."):
    return dict(id=key, target=target, sentence=sentence, replacement=translation,
                translations=[translation], alternatives=[], document_name="paper.pdf", page=1)


def semantic(key="cloud-key"):
    card = site_card(key)
    card.update(semantic=True, lemma="fair", sense_definition_en="just",
                contexts=[dict(source="reader", target=card["target"], sentence=card["sentence"],
                               replacement=card["replacement"])])
    return card


def run(col, cards, history=(), add=True, deck=1):
    return OfficialAnkiAdapter()._reconcile(col, cards, add=add, deck_id=deck, known_links=history)


def test_adopts_both_cloud_directions_and_suppresses_additional_site_ids(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        source = semantic()
        notes = [OfficialAnkiAdapter._add_note(col, source, side, 1) for side in ("meaning", "recall")]
        before = [(note.id, note.guid, note.fields, [c.id for c in note.cards()]) for note in notes]
        alias = semantic("site-key")
        alias["sense_definition_en"] = "Different wording on the server"
        second = site_card("another-key", sentence="A fair decision.")
        preview, existing, missing = run(col, [alias, second], add=False)
        assert (existing, missing) == (2, 0)
        links, existing, missing = run(col, [alias, second], preview)
        assert (existing, missing) == (2, 0)
        assert [link["note_id"] for link in links] == [note.id for note in notes]
        for nid, guid, fields, cids in before:
            actual = col.get_note(nid)
            assert actual.guid == guid and actual.fields == fields
            assert "anki_papers::site-key" not in actual.tags
            assert [c.id for c in actual.cards()] == cids
        assert col.note_count() == 2


def test_partial_prior_pair_and_user_deleted_link_do_not_regenerate(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        card = semantic()
        meaning = OfficialAnkiAdapter._add_note(col, card, "meaning", 1)
        links, existing, missing = run(col, [card])
        assert (existing, missing, col.note_count()) == (1, 0, 1)
        col.remove_notes([meaning.id])
        links, existing, missing = run(col, [card], links)
        assert (existing, missing, col.note_count()) == (0, 0, 0)
        assert [r["deleted"] for r in links] == [True]
        links[0]["deleted_at"] = "2026-11-30"
        assert run(col, [card], links) == ([], 0, 0)


def test_known_guid_beats_reused_numeric_id_and_reserves_owner(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        card = site_card("managed")
        owner = OfficialAnkiAdapter._add_note(col, card, "meaning", 1)
        other = col.new_note(col.models.by_name("Basic"))
        other.fields = ["Personal", "Unrelated"]
        col.add_note(other, DeckId(1))
        history = [dict(site_card_id=card["id"], direction="meaning", note_id=other.id, note_guid=owner.guid)]
        links, _, _ = run(col, [site_card("alias"), card], history)
        assert [(r["site_card_id"], r["note_id"]) for r in links] == [("managed", owner.id)]
        assert col.get_note(other.id).tags == []
        col.remove_notes([owner.id])
        links, _, _ = run(col, [card], history)
        assert links[0]["deleted"]
        assert col.note_count() == 1


def test_semantic_updates_require_unchanged_previously_synced_fields(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        card = semantic()
        links, _, _ = run(col, [card])
        note = col.get_note(links[0]["note_id"])
        note.fields[0] = "Manually edited in Anki"
        col.update_note(note)
        new = dict(source="reader", target="fair", sentence="A fair test.", replacement="справедливый")
        card["contexts"].append(new)
        links, _, _ = run(col, [card], links)
        assert col.get_note(links[0]["note_id"]).fields[0] == "Manually edited in Anki"
        assert "test." in col.get_note(links[1]["note_id"]).fields[0]


def test_dupes_in_one_batch_distinct_senses_and_ambiguous_remote(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        one = site_card("one")
        alias = site_card("alias", sentence="A fair judgment.")
        distinct = site_card("two", translation="ярмарка", sentence="I enjoyed the fair.")
        assert run(col, [one, alias, distinct], add=False)[1:] == (0, 4)
        assert run(col, [one, alias, distinct])[1:] == (0, 4)
        assert col.note_count() == 4
        OfficialAnkiAdapter._add_note(col, site_card("duplicate"), "meaning", 1)
        links, _, _ = run(col, [site_card("restored")])
        assert [r["direction"] for r in links] == ["recall"]
        assert col.note_count() == 5


def test_unlinked_alias_cannot_reintroduce_deleted_sense(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        card = site_card("managed")
        links, _, _ = run(col, [card])
        col.remove_notes([r["note_id"] for r in links])
        alias = site_card("alias", sentence="The result was fair.")
        results, _, missing = run(col, [alias, card], links)
        assert missing == col.note_count() == 0
        assert all(row["deleted"] for row in results)


def test_untagged_vocabulary_requires_both_fields_and_selected_deck(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        second = col.decks.id("Vocabulary")
        basic = col.new_note(col.models.by_name("Basic"))
        basic.fields = ["fair", "справедливый"]
        col.add_note(basic, DeckId(second))
        card = site_card("site-key")
        assert run(col, [card], add=False, deck=None) == ([], 0, 0)
        assert run(col, [card], add=False, deck=1) == ([], 0, 2)
        assert run(col, [site_card("market", translation="ярмарка")], add=False, deck=second) == ([], 0, 2)
        links, existing, missing = run(col, [card], deck=second)
        assert (existing, missing, col.note_count()) == (1, 0, 1)
        assert links[0]["note_id"] == basic.id and links[0]["direction"] == "meaning"
        retained = col.get_note(basic.id)
        assert retained.tags == [] and retained.fields == ["fair", "справедливый"]
        col.remove_notes([basic.id])
        links, _, _ = run(col, [card], links, deck=second)
        assert links[0]["deleted"]
        assert col.note_count() == 0


def test_reverse_personal_basic_with_custom_tags_matches_exact_translation_and_word(tmp_path):
    with closing(Collection(str(tmp_path / "col.anki2"))) as col:
        basic = col.new_note(col.models.by_name("Basic"))
        basic.fields = ["справедливый", "fair"]
        basic.tags = ["English"]
        col.add_note(basic, DeckId(1))
        links, existing, missing = run(col, [site_card("restored")])
        assert (existing, missing, col.note_count()) == (1, 0, 1)
        assert links[0]["direction"] == "recall" and col.get_note(basic.id).tags == ["English"]
