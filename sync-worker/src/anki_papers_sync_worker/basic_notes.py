"""Read-only vocabulary matches for ordinary two-field, one-direction Basic notes."""
from __future__ import annotations

from collections import defaultdict
import html
import re


def visible(field: str) -> str:
    if re.search(r"<(?:img|audio|video|script|style)\b|\[sound:", field, re.I):
        return ""
    value = re.sub(r"<br\s*/?>", " ", field, flags=re.I)
    value = html.unescape(re.sub(r"<[^>]*>", "", value))
    return " ".join(value.casefold().split()).lstrip("• ").strip()


def _basic_model(model) -> bool:
    fields, templates = model["flds"], model["tmpls"]
    if model["type"] != 0 or len(fields) != 2 or len(templates) != 1:
        return False
    question = templates[0]["qfmt"].strip()
    back = "{{" + fields[1]["name"] + "}}"
    return question == "{{" + fields[0]["name"] + "}}" and back in templates[0]["afmt"]


class BasicNotes:
    def __init__(self, collection, deck_id):
        self.fields = defaultdict(set)
        self.preview = deck_id is None
        models = {int(m["id"]) for m in collection.models.all() if _basic_model(m)}
        if not models:
            return
        sql = """SELECT n.id,n.mid,n.flds,n.tags FROM notes n WHERE EXISTS(SELECT 1 FROM cards c WHERE c.nid=n.id"""
        args = []
        if deck_id is not None:
            sql += " AND (c.did=? OR c.odid=?)"
            args = [deck_id, deck_id]
        for nid, mid, fields, tags in collection.db.all(sql + ")", *args):
            labels = tags.casefold().split()
            if mid not in models or "rebuild" in labels or any(
                label.startswith(("anki_papers::", "direction::", "card::")) for label in labels
            ):
                continue
            pair = fields.split("\x1f")
            if len(pair) == 2:
                key = (visible(pair[0]), visible(pair[1]))
                if all(key):
                    self.fields[key].add(int(nid))

    def candidates(self, pairs):
        matched = set()
        for pair in pairs:
            matched.update(self.fields.get(pair, ()))
        # No destination deck yet: skip possible duplicates but do not persist a
        # link in a different deck. Recheck once the user selects a destination.
        return {0} if self.preview and matched else matched
