"""cards / article_contexts."""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any

from pypdf.errors import PdfReadError

from articles_to_anki.cards.context_selection import (
    _article_context_candidate,
    _article_context_is_readable,
    _article_context_score,
    _select_article_context_candidates,
)
from articles_to_anki.cards.llm_cache import _llm_cache_dir, context_approval_cached
from articles_to_anki.cards.review import evidence_hash
from articles_to_anki.cards.text import source_example_key
from articles_to_anki.storage.anki_deletions import dismissed_examples, record_site_deletion
from articles_to_anki.storage.card_review_queue import enqueue_card_review
from articles_to_anki.constants import (
    ARTICLE_CONTEXT_LIMIT,
    CONTEXT_APPROVAL_CANDIDATE_LIMIT,
    CONTEXT_CANDIDATES_PER_DOCUMENT,
    LOGGER,
    MAX_CONTEXT_APPROVAL_EXAMPLES,
)
from articles_to_anki.documents.text_cache import load_or_extract_document_text
from articles_to_anki.enrichment.contexts import approve_context_candidates
from articles_to_anki.enrichment.prompts import DEFAULT_SEMANTIC_MODEL
from articles_to_anki.extraction.search import (
    document_word_index,
    find_article_contexts,
    find_variant_article_contexts,
)
from articles_to_anki.extraction.types import DocumentWordIndex
from articles_to_anki.models import ContextCandidate, TargetContext


def refresh_article_contexts(
    database: sqlite3.Connection,
    user_id: int,
    *,
    card_ids: set[str] | None = None,
    data_dir: Path | None = None,
) -> set[str]:
    """Mine uploaded PDFs for extra meaning-only contexts.

    Exact occurrences plus imprecise word-formation matches (impair -> impaired)
    are collected, then the semantic model approves only the sentences that teach
    the card's exact sense. Without an API key a conservative offline fallback
    keeps the legacy lexical-overlap selection.
    """
    parameters: list[Any] = [user_id]
    card_filter = ""
    if card_ids is not None:
        if not card_ids:
            return set()
        placeholders = ",".join("?" for _ in card_ids)
        card_filter = f" AND id IN ({placeholders})"
        parameters.extend(sorted(card_ids))
    cards = database.execute(
        f"""SELECT * FROM cards
            WHERE user_id = ? AND semantic_version = 1{card_filter}
            ORDER BY created_at""",
        parameters,
    ).fetchall()
    documents = database.execute(
        """SELECT id, user_id, name, source_path, stored_path, text_path FROM documents
           WHERE user_id = ? AND kind = 'pdf' ORDER BY created_at""",
        (user_id,),
    ).fetchall()
    dismissed = dismissed_examples(database, user_id)
    parsed_documents = []
    for document in documents:
        try:
            parsed = load_or_extract_document_text(database, document)
            parsed_documents.append((document, parsed))
        except (OSError, PdfReadError, RuntimeError, TypeError, ValueError) as exc:
            LOGGER.warning(
                "Could not load article text for %s: %s", document["name"], exc
            )
            continue

    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    model = os.environ.get("OPENROUTER_SEMANTIC_MODEL", DEFAULT_SEMANTIC_MODEL)
    word_indexes: dict[str, DocumentWordIndex] = {}
    proposals = []
    for card in cards:
        contexts = [
            item
            for item in json.loads(card["contexts_json"] or "[]")
            if isinstance(item, dict)
        ]
        retained = [item for item in contexts if item.get("source") != "article_context"]
        published = [item for item in contexts if item.get("source") == "article_context" and not item.get("pending_review")]
        if len(published) >= ARTICLE_CONTEXT_LIMIT:
            continue
        excluded = {source_example_key(item["target"], item["sentence"])
                    for item in json.loads(card["review_exclusions_json"] or "[]")}
        targets = {
            " ".join(str(value).casefold().split())
            for value in (
                str(card["lemma"] or ""),
                str(card["family_key"] or ""),
                *(str(item.get("target") or "") for item in retained),
            )
            if value.strip()
        }
        known_sentences = {
            " ".join(str(item.get("sentence") or "").casefold().split())
            for item in retained + published
        }
        candidates: list[dict[str, Any]] = []
        for document, parsed in parsed_documents:
            index = word_indexes.get(document["id"])
            if index is None:
                index = document_word_index(parsed)
                word_indexes[document["id"]] = index
            collected: list[tuple[bool, TargetContext]] = [
                (True, occurrence)
                for occurrence in find_article_contexts(parsed, sorted(targets))
            ]
            collected.extend(
                (False, occurrence)
                for occurrence in find_variant_article_contexts(
                    parsed,
                    sorted(targets),
                    index=index,
                )
            )
            for exact, occurrence in collected[:CONTEXT_CANDIDATES_PER_DOCUMENT]:
                key = source_example_key(occurrence.target, occurrence.sentence)
                sentence_key = key[1]
                if sentence_key in known_sentences or key in dismissed or key in excluded:
                    continue
                if not _article_context_is_readable(occurrence.sentence):
                    continue
                score = _article_context_score(
                    card,
                    retained,
                    occurrence.target,
                    occurrence.sentence,
                    targets,
                )
                candidates.append(
                    _article_context_candidate(
                        card,
                        document,
                        occurrence.target,
                        occurrence.sentence,
                        occurrence.source_page,
                        occurrence.id,
                        exact=exact,
                        score=score,
                    )
                )
                known_sentences.add(sentence_key)
        if not candidates:
            continue
        approved: set[str] | None = None
        if api_key:
            approval_candidates = candidates[:CONTEXT_APPROVAL_CANDIDATE_LIMIT]
            approval_request = {
                "leader": str(card["lemma"] or card["family_key"] or card["target"]),
                "definition": str(card["sense_definition_en"] or ""),
                "translations": json.loads(card["translations_json"]),
                "known_contexts": [
                    " ".join(str(item.get("sentence") or "").split())
                    for item in retained[:MAX_CONTEXT_APPROVAL_EXAMPLES]
                    if item.get("sentence")
                ],
                "candidates": [
                    ContextCandidate(
                        id=str(item["id"]),
                        surface=str(item["target"]),
                        sentence=str(item["sentence"]),
                    )
                    for item in approval_candidates
                ],
            }
            try:
                if data_dir is not None:
                    approved = context_approval_cached(
                        _llm_cache_dir(data_dir),
                        user_id,
                        api_key=api_key,
                        model=model,
                        **approval_request,
                    )
                else:
                    approved = approve_context_candidates(
                        api_key=api_key,
                        model=model,
                        **approval_request,
                    )
            except Exception:
                LOGGER.warning(
                    "Article-context approval failed for card %s; "
                    "falling back to lexical selection",
                    card["id"],
                )
                approved = None
        selected = published + [
            {**item, "replacement": "", "pending_review": True}
            for item in _select_article_context_candidates(candidates, approved, published=published)
        ]
        if retained + selected != contexts:
            proposals.append((card, retained, selected))

    return _apply_mined_contexts(database, user_id, {doc["id"] for doc in documents}, proposals)


def _merge_after_review(scanned, current, selected):
    """Append new proposals if the only intervening change was a completed review."""
    if (current["review_status"] != "ready" or current["reviewed_evidence"] == scanned["reviewed_evidence"]
            or current["reviewed_evidence"] != evidence_hash(current)):
        return None
    if any(scanned[key] != current[key] for key in ("document_id", "target", "lemma", "part_of_speech", "sense_definition_en")):
        return None
    kept = json.loads(current["contexts_json"])
    previous = json.loads(scanned["contexts_json"])
    excluded = {source_example_key(item["target"], item["sentence"])
                for item in json.loads(current["review_exclusions_json"] or "[]")}

    def origin(item):
        return {key: value for key, value in item.items()
                if key not in {"translations", "replacement", "reviewed", "pending_review"}}

    expected = [origin(item) for item in previous if item["source"] != "article_context"
                or source_example_key(item["target"], item["sentence"]) not in excluded]
    if expected != [origin(item) for item in kept]:
        return None
    old_ids = {item["id"] for item in previous}
    known_sentences = {source_example_key(item["target"], item["sentence"])[1] for item in kept}
    fresh = []
    for item in selected:
        key = source_example_key(item["target"], item["sentence"])
        if item.get("pending_review") and item["id"] not in old_ids and key not in excluded and key[1] not in known_sentences:
            fresh.append(item)
    published = [item for item in kept if item["source"] == "article_context"]
    return kept + _select_article_context_candidates(fresh, {item["id"] for item in fresh}, published=published)


def _apply_mined_contexts(
    database: sqlite3.Connection,
    user_id: int,
    scanned_document_ids: set[str],
    proposals: list[tuple[sqlite3.Row, list[dict], list[dict]]],
) -> set[str]:
    """Apply the finished analyses and the caller's sync job in one short transaction."""
    changed: set[str] = set()
    if not proposals:
        return changed
    if not database.in_transaction:
        database.execute("BEGIN IMMEDIATE")
    live_documents = {row[0] for row in database.execute(
        "SELECT id FROM documents WHERE user_id = ? AND kind = 'pdf'", (user_id,),
    )}
    if live_documents - scanned_document_ids:
        # The new upload schedules a refresh over the larger library. A stale
        # subset must not win the compare-and-set against that refresh.
        return changed
    dismissed = dismissed_examples(database, user_id)
    for card, retained, selected in proposals:
        # A reader may remove the suggested source or its article during approval.
        selected = [item for item in selected if item["document_id"] in live_documents
                    and source_example_key(item["target"], item["sentence"]) not in dismissed]
        current = database.execute("SELECT * FROM cards WHERE id=? AND user_id=? AND semantic_version=1",
                                   (card["id"], user_id)).fetchone()
        if current is None:
            continue
        updated = retained + selected
        if card["contexts_json"] != current["contexts_json"]:
            updated = _merge_after_review(card, current, selected)
        if updated is None or updated == json.loads(current["contexts_json"] or "[]"):
            continue
        wrote = database.execute(
            """UPDATE cards SET contexts_json = ?, csv_exported_at = NULL,
               apkg_exported_at = NULL, anki_synced_at = NULL
               WHERE id = ? AND user_id = ? AND contexts_json IS ?""",
            (json.dumps(updated, ensure_ascii=False), card["id"], user_id, current["contexts_json"]),
        )
        if wrote.rowcount:
            enqueue_card_review(database, card["id"])
            changed.add(str(card["id"]))
    return changed


def remove_article_contexts_for_document(
    database: sqlite3.Connection,
    user_id: int,
    document_id: str,
) -> set[str]:
    changed: set[str] = set()
    cards = database.execute(
        """SELECT id, contexts_json FROM cards
           WHERE user_id = ? AND semantic_version = 1""",
        (user_id,),
    ).fetchall()
    for card in cards:
        contexts = json.loads(card["contexts_json"] or "[]")
        retained = [
            item
            for item in contexts
            if not (
                isinstance(item, dict)
                and item.get("source") == "article_context"
                and str(item.get("document_id")) == document_id
            )
        ]
        if retained == contexts:
            continue
        kept_examples = {source_example_key(item["target"], item["sentence"]) for item in retained}
        removed = [item for item in contexts if item not in retained
                   and source_example_key(item["target"], item["sentence"]) not in kept_examples]
        record_site_deletion(database, user_id, card["id"], removed)
        database.execute(
            """UPDATE cards SET contexts_json = ?, csv_exported_at = NULL,
               apkg_exported_at = NULL, anki_synced_at = NULL
               WHERE id = ? AND user_id = ?""",
            (json.dumps(retained, ensure_ascii=False), card["id"], user_id),
        )
        enqueue_card_review(database, card["id"])
        changed.add(str(card["id"]))
    return changed
