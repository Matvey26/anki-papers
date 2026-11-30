"""Edit the owned context attribute and its static fallback inside Anki HTML."""
from __future__ import annotations

from dataclasses import dataclass
import html
import json
import re
from html.parser import HTMLParser

_ATTRIBUTE = re.compile(r"""\sdata-contexts\s*=\s*(["'])(.*?)\1""", re.I | re.S)


class PayloadTag(HTMLParser):
    def __init__(self, field, css, side):
        super().__init__()
        self.tags = []
        self.css = css
        self.side = side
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


@dataclass
class SemanticPayload:
    key: str
    contexts: list[dict]
    field: str
    value_start: int
    value_end: int
    body_start: int
    side: str

    def with_contexts(self, updated: list[dict]) -> str:
        if updated == self.contexts:
            return self.field
        field = self.field
        if updated[:len(self.contexts)] == self.contexts:
            # An adopted note may use custom JSON spacing or escape sequences.
            # Appending needs only one insertion before its original closing bracket.
            raw = field[self.value_start:self.value_end].rstrip()
            if raw.endswith("]"):
                pos = self.value_start + len(raw) - 1
                extra = json.dumps(updated[len(self.contexts):], ensure_ascii=False)[1:-1]
                return field[:pos] + "," + html.escape(extra, quote=True) + field[pos:]
        if updated[0] != self.contexts[0]:
            old, new = (self.fallback(item) for item in (self.contexts[0], updated[0]))
            # Change only the original fallback fragment inside the managed container;
            # preserve any personal annotation before/after it and the answer script.
            end = field.find("</div>", self.body_start)
            if end >= self.body_start and field.count(old, self.body_start, end) == 1:
                pos = field.index(old, self.body_start, end)
                field = field[:pos] + new + field[pos + len(old):]
        value = html.escape(json.dumps(updated, ensure_ascii=False), quote=True)
        return field[:self.value_start] + value + field[self.value_end:]

    def fallback(self, item):
        return f"<b>{item['answer']}</b>" if self.side == "answer" else item[self.side]


def payload(field, direction, *, answer=False):
    side = "front" if direction == "meaning" else "recall"
    css = "anki-papers-semantic-answer" if answer else "anki-papers-semantic"
    openings = PayloadTag(field, css, side).tags
    if len(openings) != 1 or openings[0] is None:
        return None
    opening, values = openings[0]
    matches = list(_ATTRIBUTE.finditer(opening))
    if len(matches) != 1 or field.count(opening) != 1:
        return None
    match = matches[0]
    if html.unescape(match.group(2)) != values["data-contexts"]:
        return None
    try:
        contexts = json.loads(values["data-contexts"])
    except (TypeError, ValueError):
        return None
    if not values.get("data-key") or not isinstance(contexts, list) or not contexts:
        return None
    if not all(isinstance(c, dict) and all(isinstance(c.get(k), str) for k in
               ("front", "answer", "source", "recall")) for c in contexts):
        return None
    start = field.index(opening)
    return SemanticPayload(values["data-key"], contexts, field, start + match.start(2),
                           start + match.end(2), start + len(opening), "answer" if answer else side)
