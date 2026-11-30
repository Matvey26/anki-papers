"""Append new site examples without overwriting personal edits in adopted notes."""
from __future__ import annotations

import json

from .context_identity import rendered_passage
from .note_matching import field_hash
from .rendering import _card_sides, _semantic_context_enabled, rendered_contexts
from .semantic_payload import payload


def extend_adopted(collection, note, card, direction, previous, add):
    """Return the field hash and observed site IDs, or None for ordinary managed/Basic notes."""
    old_hash = previous.get("field_hash")
    baseline = previous.get("context_ids_json")
    if not card.get("semantic") or (old_hash and baseline is None) or len(note.fields) < 2:
        return None
    front = payload(note.fields[0], direction)
    back = payload(note.fields[1], direction, answer=True)
    if (front is None or back is None or front.key != back.key or front.contexts != back.contexts
            or f"anki_papers::{front.key}" not in note.tags):
        return (old_hash, baseline) if baseline is not None else None
    if baseline is None and front.key == card["id"] and list(note.fields[:2]) == list(_card_sides(card, direction)):
        return None

    site = {str(c["id"]): c for c in card.get("contexts", ())
            if c.get("id") and _semantic_context_enabled(c, direction)}
    if baseline is None:
        return field_hash(note), json.dumps(sorted(site))
    if not add or old_hash != field_hash(note):
        return old_hash, baseline
    observed = set(json.loads(baseline))
    fresh = [value for key, value in site.items() if key not in observed]
    if fresh:
        known = {rendered_passage(item) for item in front.contexts}
        updated = list(front.contexts)
        for item in rendered_contexts({**card, "contexts": fresh}, direction):
            identity = rendered_passage(item)
            if identity not in known:
                known.add(identity)
                updated.append(item)
        if updated != front.contexts:
            note.fields[0] = front.with_contexts(updated)
            note.fields[1] = back.with_contexts(updated)
            collection.update_note(note)
    return field_hash(note), json.dumps(sorted(site))
