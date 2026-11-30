"""Reconnect restored PDF highlights to the vocabulary groups in a downloaded collection."""
from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

from .note_matching import Markup, normalized, note_evidence


def _cloud_groups(path: Path):
    """Trust groups only when both unique notes carry the same managed key."""
    pairs = defaultdict(dict)
    descriptions = {}
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as mirror:
        for tags, fields in mirror.execute("SELECT tags,flds FROM notes"):
            tags = set(tags.split())
            if "rebuild" in tags or not any(tag.startswith("anki_papers::") for tag in tags):
                continue
            note = SimpleNamespace(fields=fields.split("\x1f"))
            meta = Markup(note.fields[0]).metadata
            key = meta.get("data-key")
            side = {"front": "meaning", "recall": "recall"}.get(meta.get("data-side"))
            if not key or not side or f"anki_papers::{key}" not in tags:
                continue
            if side == "meaning" and len(note.fields) >= 2:
                # Semantic exports place the definition after the answer script.
                detail = note.fields[1].rpartition("</script>")[2]
                definition = re.search(r"<small>([^<>]+)</small>\s*$", detail)
                families = [tag.removeprefix("family::").replace("_", " ")
                            for tag in tags if tag.startswith("family::")]
                descriptions[key] = (
                    families[0] if len(families) == 1 else "",
                    "".join(Markup(definition[1]).text) if definition else "",
                )
            sides = pairs[key]
            sides[side] = None if side in sides else note_evidence(note, side)

    by_sentence = defaultdict(lambda: defaultdict(set))
    by_excerpt = defaultdict(set)
    for key, sides in pairs.items():
        if set(sides) != {"meaning", "recall"} or not all(sides.values()):
            continue
        for evidence in sides.values():
            for target, sentence in evidence.passages:
                by_sentence[sentence][target].add(key)
                for window in _windows(target, sentence):
                    by_excerpt[window].add(key)
    return by_sentence, by_excerpt, descriptions


def _windows(target, sentence):
    # Older exports clipped long sentences at different offsets. Require an
    # exact excerpt on both sides of the selected word and a unique group.
    for match in re.finditer(r"(?<!\w)" + re.escape(target) + r"(?!\w)", sentence):
        left = sentence[max(0, match.start() - 24):match.start()]
        right = sentence[match.end():match.end() + 24]
        if len(left) == len(right) == 24:
            yield target, left, right


def _same_selection(target: str, other: str) -> bool:
    # Old PDF annotations sometimes covered adjacent words ("It comprises"),
    # or a single token of a phrase. Require exactly the same source sentence.
    short, long = sorted((target, other), key=len)
    return f" {short} " in f" {long} "


def _group_for(highlight, passages):
    sentence = normalized(highlight["sentence"])
    by_sentence, by_excerpt, _ = passages
    terms = by_sentence.get(sentence, {})
    target = normalized(highlight["target"])
    keys = terms.get(target) or {
        key for term, ids in terms.items() if _same_selection(target, term) for key in ids
    }
    if not keys:
        keys = {key for window in _windows(target, sentence) for key in by_excerpt.get(window, ())}
    return next(iter(keys)) if len(keys) == 1 else None


def _source_context(highlight, leader, definition):
    return {
        "id": highlight["id"], "source": "user_pdf", "target": highlight["target"],
        "sentence": highlight["sentence"], "replacement": highlight["replacement"],
        "translations": json.loads(highlight["translations_json"])[:4],
        "lemma": leader, "family_key": leader, "sense_definition_en": definition,
        "part_of_speech": "other",  # The exported note does not encode a part of speech.
    }


def adopt_recovered_clusters(db, user_id, collection_path, known_links):
    """Group local legacy cards by direct evidence in the cloud, inside caller transaction.

    Already tracked rows keep their identity. Do not rewrite personal Anki notes
    or invent example sentences from inferred translations.
    """
    rows = db.execute(
        """SELECT h.*, c.id AS card_id FROM cards c
           JOIN card_highlights ch ON ch.card_id=c.id
           JOIN highlights h ON h.id=ch.highlight_id AND h.user_id=c.user_id
           WHERE c.user_id=? AND c.semantic_version=0 AND c.anki_synced_at IS NULL
             AND c.csv_exported_at IS NULL AND c.apkg_exported_at IS NULL
             AND NOT EXISTS (SELECT 1 FROM anki_note_links n WHERE n.site_card_id=c.id)
             AND NOT EXISTS (SELECT 1 FROM anki_sync_history s WHERE s.site_card_id=c.id)
           ORDER BY c.created_at, c.id, h.created_at, h.id""", (user_id,)
    ).fetchall()
    if not rows:
        return False
    reserved = {link["site_card_id"] for link in known_links}
    passages = _cloud_groups(collection_path)
    per_card = defaultdict(list)
    for row in rows:
        if row["card_id"] not in reserved:
            per_card[row["card_id"]].append(row)
    groups = defaultdict(list)
    for members in per_card.values():
        keys = {_group_for(row, passages) for row in members}
        if len(keys) == 1 and None not in keys:
            groups[keys.pop()].extend(members)

    for key, members in groups.items():
        family, definition = passages[2][key]
        leader = family or members[0]["target"]
        anchor = next((row for row in members if normalized(row["target"]) == normalized(leader)), members[0])
        card_id = anchor["card_id"]
        contexts = [_source_context(row, leader, definition) for row in members]
        translations = list(dict.fromkeys(t for ctx in contexts for t in ctx["translations"]))
        db.execute(
            """UPDATE cards SET semantic_version=1, lemma=?, family_key=?,
               part_of_speech='other', sense_definition_en=?, contexts_json=?, translations_json=?
               WHERE id=? AND user_id=?""",
            (leader, leader, definition, json.dumps(contexts, ensure_ascii=False), json.dumps(translations, ensure_ascii=False),
             card_id, user_id),
        )
        for redundant in dict.fromkeys(row["card_id"] for row in members if row["card_id"] != card_id):
            db.execute("UPDATE card_highlights SET card_id=? WHERE card_id=?", (card_id, redundant))
            db.execute("DELETE FROM cards WHERE id=? AND user_id=?", (redundant, user_id))
    return bool(groups)


def preview_adopted(adapter, path, cards, known_links):
    from anki.collection import Collection

    collection = Collection(str(path))
    try:
        return adapter._reconcile(collection, cards, add=False, deck_id=None, known_links=known_links)
    finally:
        collection.close()
