import json
import sqlite3
from contextlib import closing

from articles_to_anki.rebuilding.deletions import rebuild_rows
from articles_to_anki.rebuilding.semantic import rebuild_semantic_deck


def test_rebuild_keeps_separate_reviewed_senses_and_only_approved_examples(tmp_path):
    with closing(sqlite3.connect(":memory:")) as db:
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE highlights(id TEXT, user_id INTEGER, document_id TEXT, target TEXT,
                                    sentence TEXT, page INTEGER, created_at TEXT, status TEXT);
            CREATE TABLE cards(id TEXT, user_id INTEGER, semantic_version INTEGER, created_at TEXT,
                               family_key TEXT, contexts_json TEXT, translations_json TEXT,
                               sense_definition_en TEXT, sense_explanation_ru TEXT, review_exclusions_json TEXT);
            CREATE TABLE card_highlights(highlight_id TEXT, card_id TEXT);
            CREATE TABLE deleted_highlights(user_id INTEGER, target_key TEXT, sentence_key TEXT);
        """)
        for cid, sentence, gloss, explanation in [
            ("justice", "The verdict was fair.", "справедливый", "Всех судят по одним правилам."),
            ("market", "We met at the fair.", "ярмарка", "Здесь встречаются продавцы и покупатели."),
        ]:
            picked = dict(id=cid, source="reader", target="fair", sentence=sentence, replacement=gloss, reviewed=True)
            pending = {**picked, "id": "pending", "source": "article_context",
                       "sentence": "A provisional fair example.", "pending_review": True}
            rejected = {**picked, "id": "rejected", "source": "article_context", "sentence": "Not even fair."}
            db.execute("INSERT INTO cards VALUES (?, 1, 1, 'today','fair', ?, ?, 'previous', ?, ?)",
                       (cid, json.dumps([picked, pending, rejected]), json.dumps([gloss]),
                        explanation, json.dumps([rejected])))
            db.execute("INSERT INTO highlights VALUES (?,1,'doc','fair',?,1,'today','ready')", (cid, sentence))
            db.execute("INSERT INTO card_highlights VALUES (?,?)", (cid, cid))
        replay = rebuild_semantic_deck(db, 1, data_dir=tmp_path)
        assert replay["card_map"] == {"justice": "justice", "market": "market"}
        assert len(replay["cards"]) == 2
        for card in replay["cards"]:
            assert len(json.loads(card["contexts_json"])) == 1
            meaning, recall = rebuild_rows(card, {})
            assert card["sense_explanation_ru"] in meaning["Back"]
            gloss = json.loads(card["translations_json"])[0]
            assert "<b>" + gloss + "</b>" in recall["Front"]
