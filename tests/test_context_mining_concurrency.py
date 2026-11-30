"""Readers must be able to write while background PDF and model calls run."""
import json
import sqlite3

from articles_to_anki.cards import article_contexts
from articles_to_anki.cards.text import source_example_key
from articles_to_anki.documents import text_cache
from articles_to_anki.extract import DocumentText
from support_webapp import csrf, identify, make_app
from test_webapp_highlight_identity import upload


def test_mining_releases_writers_and_rechecks_sources_after_approval(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf(identify(client))
    for name in ("keep.pdf", "remove.pdf"):
        upload(client, token, name)

    path = app.config["DATABASE"]
    with sqlite3.connect(path) as db, sqlite3.connect(path, timeout=0) as reader:
        db.row_factory = sqlite3.Row
        keep, remove = db.execute("SELECT * FROM documents ORDER BY name").fetchall()
        for i in (1, 2):
            db.execute(
                """INSERT INTO cards
                   (id,user_id,document_id,target,target_normalized,sentence,page,translations_json,
                    replacement,alternatives_json,lemma,contexts_json,semantic_version,created_at)
                   VALUES (?,1,?,'robust','robust',?,1,'["стойкий"]','стойкий','[]','robust','[]',1,?)""",
                (str(i), keep["id"], f"A different robust example {i}.", str(i)),
            )
        db.commit()
        kept = "The robust implementation tolerates failures across every stage of processing."
        dismissed = "The robust design guarantees successful upgrades across different storage systems."
        removed = "The robust algorithm processes results for concurrent interactive workflows."
        parsed = []
        approvals = []

        def extract(pdf_path):
            # The second cold cache must not retain a writer from the first.
            with reader:
                reader.execute("UPDATE documents SET last_page=1 WHERE id=?", (keep["id"],))
            parsed.append(pdf_path)
            text = kept + " " + dismissed if str(pdf_path) == keep["source_path"] else removed
            return DocumentText(text=text, page_ranges=[(0, len(text))], hard_page_starts=[False])

        def approve(*, candidates, **kwargs):
            # Both the first cold-cache approval and the second card's approval
            # run while another connection can persist a real reader mutation.
            with reader:
                reader.execute("UPDATE documents SET last_page=1 WHERE id=?", (keep["id"],))
                if approvals:
                    reader.execute("DELETE FROM documents WHERE id=?", (remove["id"],))
                    reader.execute(
                        """INSERT INTO deleted_highlights
                           (highlight_id,user_id,document_id,created_at,target_key,sentence_key)
                           VALUES ('deleted',1,?,'now',?,?)""",
                        (keep["id"], *source_example_key("robust", dismissed)),
                    )
            approvals.append(candidates)
            return {item.id for item in candidates}

        monkeypatch.setattr(text_cache, "extract_document_text", extract)
        monkeypatch.setattr(article_contexts, "approve_context_candidates", approve)
        assert article_contexts.refresh_article_contexts(db, 1) == {"1", "2"}
        assert len(parsed) == len(approvals) == 2
        # Changes are still pending for the caller to queue the sync atomically.
        assert reader.execute("SELECT contexts_json FROM cards").fetchall() == [("[]",), ("[]",)]
        db.commit()
        for (saved,) in reader.execute("SELECT contexts_json FROM cards"):
            assert [item["sentence"] for item in json.loads(saved)] == [kept]
