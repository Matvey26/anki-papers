"""Changed evidence triggers a complete review, leaving the active card intact on conflict."""
import json
import sqlite3

import pytest

from articles_to_anki.cards import article_contexts
from articles_to_anki.cards.review import apply_review, evidence_hash, review_evidence
from articles_to_anki.enrichment.review import SenseReview
from articles_to_anki.extract import DocumentText
from articles_to_anki.jobs.card_review import review_changed_cards
from articles_to_anki.storage.card_review_queue import enqueue_card_review
from test_webapp_highlight_deletions import profile
from test_webapp_highlight_identity import mark


def current(db, cid):
    return db.execute("SELECT * FROM cards WHERE id=?", (cid,)).fetchone()


def answer(evidence, *, exclude=(), equivalent="устойчивый", explanation="Сохраняет свои свойства при помехах."):
    return SenseReview(
        status="ready", equivalent_ru=equivalent, explanation_ru=explanation, reason="",
        examples=[{"id": e["id"], "action": "exclude" if e["id"] in exclude else "keep",
                   "replacement_ru": "" if e["id"] in exclude else "устойчивый"} for e in evidence],
    )


def add_example(db, cid, item):
    contexts = json.loads(current(db, cid)["contexts_json"])
    with db:
        db.execute("UPDATE cards SET contexts_json=? WHERE id=?", (json.dumps([*contexts, item]), cid))
        enqueue_card_review(db, cid)


def test_review_checks_all_contexts_preserves_identity_and_dismisses_unrelated_mining(tmp_path, monkeypatch):
    db, client, _, docs, marks, cid = profile(tmp_path, monkeypatch)
    bad = {"id": "bad", "target": "robust", "sentence": "The robust flavor of this new coffee surprises the entire research team.",
           "document_id": docs[0], "source": "article_context", "pending_review": True}
    add_example(db, cid, bad)
    selected = json.loads(current(db, cid)["contexts_json"])[0]
    add_example(db, cid, {**selected, "id": "duplicate", "source": "article_context"})
    card = current(db, cid)
    evidence = review_evidence(card)
    with pytest.raises(ValueError, match="every example"), db:
        apply_review(db, 1, cid, evidence_hash(card), answer(evidence[:-1]))
    with pytest.raises(ValueError, match="reader-selected"), db:
        apply_review(db, 1, cid, evidence_hash(card), answer(evidence, exclude=[marks[0]]))
    with db:
        assert apply_review(db, 1, cid, evidence_hash(card), answer(evidence, exclude=["bad", "duplicate"])) == "ready"
    edited = current(db, cid)
    assert edited["reviewed_evidence"] == evidence_hash(edited)
    assert [c["id"] for c in json.loads(edited["review_exclusions_json"])] == ["bad"]
    assert json.loads(db.execute("SELECT removed_contexts_json FROM anki_site_deletions").fetchone()[0]) == [bad]
    assert db.execute("SELECT reason FROM sync_jobs WHERE state='queued'").fetchone()[0] == "card_reviewed"
    assert all(r[0] == "устойчивый" for r in db.execute("SELECT replacement FROM highlights"))
    monkeypatch.setattr(article_contexts, "load_or_extract_document_text", lambda *_: DocumentText(
        text=bad["sentence"], page_ranges=[(0, len(bad["sentence"]))], hard_page_starts=[False]))
    assert article_contexts.refresh_article_contexts(db, 1) == set()
    previous = json.loads(edited["contexts_json"])
    mark(client, docs[0], 18, "We tested a robust update on a second population.")
    updated = current(db, cid)
    assert json.loads(updated["contexts_json"])[:-1] == previous
    assert json.loads(updated["translations_json"]) == ["устойчивый"]
    assert updated["sense_explanation_ru"] == edited["sense_explanation_ru"]
    assert evidence_hash(updated) != updated["reviewed_evidence"]
    with db:
        assert apply_review(db, 1, cid, edited["reviewed_evidence"], answer(evidence[:-1])) == "stale"
    db.close()


def test_event_review_skips_unchanged_and_preserves_reviewed_examples_on_conflict(tmp_path, monkeypatch):
    db, _, _, docs, _, cid = profile(tmp_path, monkeypatch)
    mined = {"id": "mined", "target": "robust", "sentence": "The model tolerates failures with robust replication.",
             "document_id": docs[0], "source": "article_context", "pending_review": True}
    add_example(db, cid, mined)
    calls = []

    def reviewer(_word, evidence, **kwargs):
        with sqlite3.connect(tmp_path / "app.sqlite3", timeout=0) as competing:
            competing.execute("UPDATE documents SET last_page=1 WHERE id=?", (docs[0],))
        calls.append((evidence, kwargs["previous"]))
        return answer(evidence, exclude=["mined"] if len(calls) > 1 else [])

    def run():
        return review_changed_cards(db, model="mock", api_key="mock", reviewer=reviewer)

    assert run() == {"ready": 1}
    assert run() == {}
    assert len(calls) == 1 and calls[0][1] is None
    add_example(db, cid, {**mined, "id": "extra", "sentence": "A robust classifier handles outliers well."})
    before = current(db, cid)
    assert run() == {"mixed": 1}
    protected = current(db, cid)
    assert protected["contexts_json"] == before["contexts_json"]
    assert protected["sense_explanation_ru"] == before["sense_explanation_ru"]
    assert protected["review_status"] == "mixed" and protected["review_reason"]
    assert run() == {}
    assert calls[-1][1]["explanation_ru"] == before["sense_explanation_ru"]
    assert all(item.get("reviewed") for item in calls[-1][0] if item["id"] != "extra")
    db.close()


def test_event_review_does_not_overwrite_concurrent_source_edits_or_record_failed_attempt(tmp_path, monkeypatch):
    db, _, _, _, _, cid = profile(tmp_path, monkeypatch)
    def fail(*args, **kwargs):
        raise OSError("unreachable")
    assert review_changed_cards(db, model="mock", api_key="mock", reviewer=fail) == {"failed": 1}
    assert current(db, cid)["reviewed_evidence"] is None

    assert review_changed_cards(db, model="mock", api_key="mock", reviewer=fail) == {}
    with db:
        db.execute("UPDATE card_review_queue SET available_at=0 WHERE card_id=?", (cid,))

    def racer(_word, evidence, **_kwargs):
        with sqlite3.connect(tmp_path / "app.sqlite3", timeout=0) as other:
            other.row_factory = sqlite3.Row
            add_example(other, cid, {"id": "extra", "target": "robust", "sentence": "A robust classifier.",
                                     "source": "user_pdf"})
        return answer(evidence)
    assert review_changed_cards(db, model="mock", api_key="mock", reviewer=racer) == {"stale": 1}
    assert current(db, cid)["reviewed_evidence"] is None
    assert review_changed_cards(
        db, model="mock", api_key="mock", reviewer=lambda word, evidence, **kwargs: answer(evidence)
    ) == {"ready": 1}
    assert current(db, cid)["reviewed_evidence"] == evidence_hash(current(db, cid))
    db.close()


def test_bad_provider_language_or_sentence_translation_is_retried_on_a_different_endpoint(monkeypatch):
    from articles_to_anki.enrichment import review
    evidence = [{"id": "source", "target": "walks", "sentence": "He walks with his family every weekend.", "source": "reader"}]
    base = answer(evidence, equivalent="гулять", explanation="Ходить пешком для удовольствия.").model_dump()
    for broken in ("гуляет每个周末", "Каждые выходные он гуляет вместе со своей семьёй"):
        attempts = []
        def send(payload, _api_key):
            data = {**base, "examples": [{"id": "source", "action": "keep",
                                          "replacement_ru": "гуляет" if attempts else broken}]}
            attempts.append(json.loads(json.dumps(payload)))
            return {"provider": "Baidu", "choices": [{"message": {"content": json.dumps(data)}}]}
        monkeypatch.setattr(review.client, "_post_json", send)
        good = review.review_sense("walk", evidence, model="deepseek/test:floor", api_key="invalid")
        assert good.examples[0].replacement_ru == "гуляет"
        assert len(attempts) == 2 and attempts[1]["provider"]["ignore"] == ["baidu"]
        assert attempts[0]["reasoning"] == {"effort": "low", "exclude": True}
    with pytest.raises(ValueError, match="reason"):
        SenseReview.model_validate({**base, "status": "uncertain", "reason": "Смысл不清楚"})
