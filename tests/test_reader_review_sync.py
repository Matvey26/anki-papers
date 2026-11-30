"""A new reader selection reviews its own sense and updates the existing Anki pair."""
import sqlite3
from contextlib import closing

from anki.collection import Collection
from anki_papers_sync_worker.note_matching import semantic_contexts
from anki_papers_sync_worker.worker import SyncWorker

from articles_to_anki.cards import llm_cache
from articles_to_anki.enrichment.review import SenseReview
from articles_to_anki.jobs.card_review import review_changed_cards
from support_webapp import csrf, identify, install_fake_enrichment, make_app
from test_note_adoption import run as reconcile
from test_webapp_highlight_identity import SENTENCE, mark, upload


COFFEE = "The coffee has a robust flavor."
DESIGN = "We chose a robust design for this experiment."


def test_reader_review_updates_only_the_pair_for_the_selected_sense(tmp_path, monkeypatch):
    install_fake_enrichment(monkeypatch)
    classify = llm_cache.analyse_cluster_assignment

    def classify_sense(target, normalized, sentence, candidates, **kwargs):
        analysis = classify(target, normalized, sentence, candidates, **kwargs)
        if sentence == COFFEE:
            return analysis.model_copy(update={"cluster_id": "new_cluster", "cluster_definition_en": "strong in flavor"})
        return analysis

    monkeypatch.setattr(llm_cache, "analyse_cluster_assignment", classify_sense)
    app = make_app(tmp_path)
    client = app.test_client()
    upload(client, csrf(identify(client)), "reader.pdf")
    reviews = []

    def review(lemma, evidence, *, previous, **_):
        assert lemma == "robust"
        examples = {e["sentence"]: e["id"] for e in evidence}
        reviews.append((examples, previous))
        if COFFEE in examples:
            gloss, explanation = "насыщенный", "Вкус кофе ярко выражен."
        elif DESIGN in examples:
            gloss, explanation = "устойчивый", "Такой результат сохраняется даже при изменении условий."
        else:
            gloss, explanation = "надёжный", "На такой результат можно положиться."
        return SenseReview(status="ready", reason="", equivalent_ru=gloss, explanation_ru=explanation,
                           examples=[{"id": key, "action": "keep", "replacement_ru": gloss}
                                     for key in examples.values()])

    with closing(sqlite3.connect(app.config["DATABASE"])) as db, closing(Collection(str(tmp_path / "test.anki2"))) as col:
        db.row_factory = sqlite3.Row
        document, uid = db.execute("SELECT id,user_id FROM documents").fetchone()
        original = mark(client, document, 0, SENTENCE)
        coffee = mark(client, document, 70, COFFEE)
        affected_id = db.execute("SELECT card_id FROM card_highlights WHERE highlight_id=?", (original,)).fetchone()[0]
        other_id = db.execute("SELECT card_id FROM card_highlights WHERE highlight_id=?", (coffee,)).fetchone()[0]
        assert affected_id != other_id

        def drain():
            return review_changed_cards(db, model="test", api_key="test", reviewer=review)

        assert drain() == {"ready": 2}
        links, _, _ = reconcile(col, SyncWorker._cards(db, uid))
        assert len(links) == 4
        before = {l["note_id"]: col.get_note(l["note_id"]).fields for l in links}
        schedules = col.db.all("SELECT id,nid,did,due,ivl,reps,lapses FROM cards ORDER BY id")
        reviews.clear()

        new = mark(client, document, 140, DESIGN)
        assert drain() == {"ready": 1}
        assert len(reviews) == 1
        evidence, previous = reviews[0]
        assert evidence == {SENTENCE: original, DESIGN: new}
        assert previous["equivalents_ru"] == ["надёжный"]
        observed, _, _ = reconcile(col, SyncWorker._cards(db, uid), links)
        assert {l["note_guid"] for l in observed} == {l["note_guid"] for l in links}
        assert col.db.all("SELECT id,nid,did,due,ivl,reps,lapses FROM cards ORDER BY id") == schedules
        for link in observed:
            fields = col.get_note(link["note_id"]).fields
            if link["site_card_id"] == other_id:
                assert fields == before[link["note_id"]]
                continue
            assert fields != before[link["note_id"]]
            contexts = semantic_contexts(fields[0])
            assert len(contexts) == 2
            assert all("<b>устойчивый</b>" in c["recall"] for c in contexts)
            if link["direction"] == "meaning":
                assert "Такой результат сохраняется" in fields[1]

        assert mark(client, document, 140, DESIGN) == new
        assert drain() == {}
        assert len(reviews) == 1
