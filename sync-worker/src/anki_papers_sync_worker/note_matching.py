"""Index Anki Papers notes by identity and by evidence of a shared vocabulary sense."""
from __future__ import annotations

import hashlib
import html
import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any

from .basic_notes import BasicNotes
from .rendering import _plain


def field_hash(note: Any) -> str:
    payload = json.dumps(list(note.fields[:2]), ensure_ascii=False).encode()
    return hashlib.sha256(payload).hexdigest()


def normalized(text: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _value(tags: list[str], prefix: str) -> set[str]:
    return {tag[len(prefix):] for tag in tags if tag.startswith(prefix)}


class Markup(HTMLParser):
    def __init__(self, value: str):
        super().__init__()
        self.metadata = {}
        self.text = []
        self.bold = []
        self.in_bold = False
        self.feed(value)

    def handle_starttag(self, tag, attrs):
        data = dict(attrs)
        if "data-contexts" in data and not self.metadata:
            self.metadata = data
        if tag in ("b", "strong"):
            self.in_bold = True

    def handle_endtag(self, tag):
        if tag in ("b", "strong"):
            self.in_bold = False

    def handle_data(self, text):
        self.text.append(text)
        if self.in_bold:
            self.bold.append(text)


def semantic_contexts(front_html: str) -> list[dict]:
    """Return the original per-direction semantic payload, including all source types."""
    attrs = Markup(front_html).metadata
    try:
        contexts = json.loads(attrs.get("data-contexts", "[]"))
    except (TypeError, ValueError):
        return []
    if not isinstance(contexts, list):
        return []
    return [item for item in contexts if isinstance(item, dict)]


@dataclass
class Evidence:
    passages: set[tuple[str, str]] = field(default_factory=set)
    senses: set[tuple[str, str]] = field(default_factory=set)
    basic_pairs: set[tuple[str, str]] = field(default_factory=set)

    def add(self, target, sentence, translations):
        target = normalized(target or "")
        if not target:
            return
        if sentence:
            self.passages.add((target, normalized(sentence)))
        for translation in translations:
            if translation and normalized(translation):
                self.senses.add((target, normalized(translation)))


def site_evidence(card: dict, direction: str) -> Evidence:
    info = Evidence()
    translations = [card.get("replacement"), *(card.get("translations") or [])]
    info.add(card.get("target"), card.get("sentence"), translations)
    info.add(card.get("lemma"), None, translations)
    for item in card.get("contexts") or []:
        if item.get("source") in {"llm_generated", "article_context"}:
            continue
        if item.get("directions") and direction not in item["directions"]:
            continue
        info.add(item.get("target"), item.get("sentence"), [item.get("replacement")])
    # Check both complete fields for personal Basic notes. Target-only matches
    # cannot distinguish e.g. "fair" as a market from "fair" as an adjective.
    for word, ru in info.senses:
        if re.search(r"[a-z]", word) and re.search(r"[а-яё]", ru):
            pair = (word, ru) if direction == "meaning" else (ru, word)
            info.basic_pairs.add(pair)
    for target, sentence in info.passages:
        for word, ru in info.senses:
            if target == word and re.search(r"[а-яё]", ru):
                if direction == "meaning":
                    info.basic_pairs.add((sentence, ru))
                else:
                    substituted = re.sub(r"(?<!\w)" + re.escape(word) + r"(?!\w)",
                                         lambda _: ru, sentence, count=1)
                    if substituted != sentence:
                        info.basic_pairs.add((substituted, word))
    return info


def note_evidence(note, direction: str) -> Evidence:
    info = Evidence()
    if len(note.fields) < 2:
        return info
    front, back = note.fields[:2]
    markup = Markup(front)
    if markup.metadata:
        for item in semantic_contexts(front):
            if not isinstance(item, dict) or item.get("source") in {"llm_generated", "article_context"}:
                continue
            values = [item.get(key) for key in ("answer", "front", "recall")]
            if not all(isinstance(v, str) for v in values):
                continue
            target, sentence, recall = values
            replacement = "".join(Markup(recall.partition("<br>")[0]).bold)
            info.add(html.unescape(target), "".join(Markup(sentence).text), [replacement])
        return info
    if direction == "meaning":
        translations = [v.strip(" •") for v in re.split(r"<br\s*/?>", back, flags=re.I)]
        info.add("".join(markup.bold), "".join(markup.text), [_plain(v) for v in translations])
    else:
        front = re.split(r"<br\s*/?>\s*<small\b", front, maxsplit=1, flags=re.I)[0]
        target = _plain(back)
        replacement = "".join(Markup(front).bold)
        if target and replacement:
            restored = re.sub(r"<(b|strong)>.*?</\1>", lambda _: html.escape(target), front,
                              count=1, flags=re.I | re.S)
            info.add(target, "".join(Markup(restored).text), [replacement])
    return info


class NoteIndex:
    def __init__(self, collection, deck_id):
        self.basic = BasicNotes(collection, deck_id)
        self.by_tag = defaultdict(set)
        self.by_passage = defaultdict(set)
        self.by_sense = defaultdict(set)
        selected = None if deck_id is None else set(collection.db.list(
            "SELECT DISTINCT nid FROM cards WHERE did=? OR odid=?", deck_id, deck_id
        ))
        for nid in collection.find_notes(
            '(tag:"anki_papers::*" OR tag:"article::*" OR tag:"card::meaning" OR tag:"card::recall") -tag:"rebuild"'
        ):
            note = collection.get_note(nid)
            tags = [tag.casefold() for tag in note.tags]
            directions = _value(tags, "direction::") | _value(tags, "card::")
            if len(directions) != 1:
                continue
            direction = next(iter(directions))
            if direction not in ("meaning", "recall"):
                continue
            for key in _value(tags, "anki_papers::"):
                self.by_tag[key, direction].add(int(nid))
            if selected is None or int(nid) in selected:
                self.index(int(nid), direction, note_evidence(note, direction))

    def index(self, nid, direction, evidence):
        for key in evidence.passages:
            self.by_passage[direction, key].add(nid)
        for key in evidence.senses:
            self.by_sense[direction, key].add(nid)

    def candidates(self, card_id, direction, evidence):
        identified = self.by_tag.get((str(card_id).casefold(), direction))
        if identified:
            return identified
        exact = set()
        for key in evidence.passages:
            exact.update(self.by_passage.get((direction, key), ()))
        if exact:
            return exact
        senses = set()
        for key in evidence.senses:
            senses.update(self.by_sense.get((direction, key), ()))
        return senses or self.basic.candidates(evidence.basic_pairs)
