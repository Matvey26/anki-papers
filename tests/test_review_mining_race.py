"""An immediate review may finish while PDF example approval is still running."""
import json
import sqlite3

import pytest

from articles_to_anki.cards import article_contexts
from articles_to_anki.cards.review import apply_review, evidence_hash, review_evidence
from articles_to_anki.extract import DocumentText
from test_semantic_review import add_example, answer, current
from test_webapp_highlight_deletions import delete, profile


@pytest.mark.parametrize("remove_highlight", [False, True])
def test_mining_keeps_finished_review_and_requires_unchanged_user_evidence(tmp_path, monkeypatch, remove_highlight):
    db, client, _, docs, marks, cid = profile(tmp_path, monkeypatch)
    bad = "We were served a robust dark coffee during the morning meeting."
    good = "The system remains robust even when the input contains several measurement errors."
    add_example(db, cid, {"id": "old-proposal", "source": "article_context", "target": "robust",
                          "sentence": bad, "document_id": docs[1], "pending_review": True})

    def document_text(_db, doc):
        text = bad + " " + good if doc["id"] == docs[1] else ""
        return DocumentText(text=text, page_ranges=[(0, len(text))], hard_page_starts=[False])

    def finish_review_during_approval(*, candidates, **_):
        with sqlite3.connect(tmp_path / "app.sqlite3", timeout=0) as worker:
            worker.row_factory = sqlite3.Row
            card = current(worker, cid)
            apply_review(worker, 1, cid, evidence_hash(card), answer(review_evidence(card), exclude=["old-proposal"]))
        if remove_highlight:
            delete(client, docs[0], marks[0])
        return {item.id for item in candidates}

    monkeypatch.setattr(article_contexts, "load_or_extract_document_text", document_text)
    monkeypatch.setattr(article_contexts, "approve_context_candidates", finish_review_during_approval)
    with db:
        changed = article_contexts.refresh_article_contexts(db, 1, card_ids={cid})
    assert changed == (set() if remove_highlight else {cid})
    card = current(db, cid)
    contexts = json.loads(card["contexts_json"])
    assert bad not in {item["sentence"] for item in contexts}
    source = [item for item in contexts if item["source"] == "user_pdf"]
    assert all(item["reviewed"] and item["replacement"] == "устойчивый" for item in source)
    mined = [item for item in contexts if item["source"] == "article_context"]
    assert [(item["sentence"], item["pending_review"]) for item in mined] == ([] if remove_highlight else [(good, True)])
    assert db.execute("SELECT evidence FROM card_review_queue WHERE card_id=?", (cid,)).fetchone()[0] == evidence_hash(card)
    db.close()
