"""Append new site contexts to a linked semantic note without replacing its original content."""
from __future__ import annotations

import html
import json
import re
from html.parser import HTMLParser

from .note_matching import Markup, field_hash, normalized, semantic_contexts
from .rendering import _card_sides

_ATTRIBUTE = re.compile(r"""\sdata-contexts\s*=\s*(["'])(.*?)\1""", re.I | re.S)


class PayloadTag(HTMLParser):
    """Locate the original semantic container without serializing the surrounding HTML."""

    def __init__(self, field, css, direction):
        super().__init__()
        self.tags = []
        self.css = css
        self.side = "front" if direction == "meaning" else "recall"
        self.feed(field)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if "data-contexts" not in values:
            return
        if (tag != "div" or self.css not in (values.get("class") or "").split()
                or values.get("data-side") != self.side or len(attrs) != len(values)):
            self.tags.append(None)
            return
        self.tags.append((self.get_starttag_text(), values))


def _payload(field, css, direction):
    openings = PayloadTag(field, css, direction).tags
    if len(openings) != 1 or openings[0] is None:
        return None
    opening, values = openings[0]
    matches = list(_ATTRIBUTE.finditer(opening))
    if len(matches) != 1 or field.count(opening) != 1:
        return None
    match = matches[0]
    raw = match.group(2).rstrip()
    if not raw.endswith("]") or html.unescape(match.group(2)) != values["data-contexts"]:
        return None
    try:
        contexts = json.loads(values["data-contexts"])
    except (TypeError, ValueError):
        return None
    if not isinstance(contexts, list) or not contexts:
        return None
    if not all(isinstance(c, dict) and all(isinstance(c.get(k), str) for k in
               ("front", "answer", "source", "recall")) for c in contexts):
        return None
    end = field.index(opening) + match.start(2) + len(raw) - 1
    return values.get("data-key"), contexts, end


def _identity(item):
    return (normalized(html.unescape(item["answer"])), normalized("".join(Markup(item["front"]).text)))


def _site_contexts(card, side):
    return {
        str(item["id"]): item for item in card.get("contexts", [])
        if item.get("id") and (not item.get("directions") or side in item["directions"])
    }


def extend_adopted(collection, note, card, direction, previous, add):
    """Return (field hash, observed site IDs), or None for ordinary service-owned/basic notes."""
    old_hash = previous.get("field_hash")
    baseline = previous.get("context_ids_json")
    if not card.get("semantic") or (old_hash and baseline is None):
        return None
    if len(note.fields) < 2:
        return None
    payloads = [_payload(f, css, direction) for f, css in
                zip(note.fields[:2], ("anki-papers-semantic", "anki-papers-semantic-answer"))]
    if any(p is None for p in payloads):
        return (old_hash, baseline) if baseline is not None else None
    key, existing, _ = payloads[0]
    if not key or f"anki_papers::{key}" not in note.tags or payloads[1][:2] != (key, existing):
        return (old_hash, baseline) if baseline is not None else None
    # A freshly created note uses the standard full renderer on subsequent syncs.
    if baseline is None and key == card["id"] and list(note.fields[:2]) == list(_card_sides(card, direction)):
        return None

    site = _site_contexts(card, direction)
    if baseline is None:
        return field_hash(note), json.dumps(sorted(site))
    if not add or old_hash != field_hash(note):
        return old_hash, baseline
    observed = set(json.loads(baseline))
    fresh = [value for key, value in site.items() if key not in observed]
    if not fresh:
        return old_hash, baseline
    # Use the official renderer for fresh content only. The existing container,
    # fallback HTML, script, translations and original JSON entries stay intact.
    rendered = _card_sides({**card, "contexts": fresh}, direction)[0]
    known = {_identity(item) for item in existing}
    extra = []
    for item in semantic_contexts(rendered):
        identity = _identity(item)
        if identity not in known:
            known.add(identity)
            extra.append(item)
    if extra:
        suffix = "," + html.escape(json.dumps(extra, ensure_ascii=False)[1:-1], quote=True)
        for index, (_, _, offset) in enumerate(payloads):
            field = note.fields[index]
            note.fields[index] = field[:offset] + suffix + field[offset:]
        collection.update_note(note)
    return field_hash(note), json.dumps(sorted(observed | site.keys()))
