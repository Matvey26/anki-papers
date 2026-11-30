"""Remove a site's explicitly withdrawn examples from a surviving Anki note."""
from __future__ import annotations

import html
import re

from .context_identity import match_passage, rendered_passage, source_passage
from .errors import PermanentSyncError
from .note_matching import field_hash
from .rendering import _card_sides, _semantic_context_enabled, rendered_contexts
from .semantic_payload import payload


def _without_removed(existing, removed, remaining):
    identities = [rendered_passage(item) for item in existing]
    available = set(identities)
    live = {source_passage(c) for c in remaining}
    rejected = {source_passage(c) for c in removed}
    # An explicitly rejected OCR variant can share every character near the
    # target with a cleaned version. Exact decisions outrank fuzzy matches.
    discard = (available & rejected) - live
    protected = set()
    for source in live:
        protected.update(match_passage(source, available - discard))
    for source in rejected - available:
        matches = match_passage(source, available - discard) - protected
        if len(matches) > 1:
            raise PermanentSyncError("ambiguous_removed_context")
        discard.update(matches)
    return [item for item, identity in zip(existing, identities) if identity not in discard]


def _basic_question(card, source, direction):
    return _card_sides({**card, **source, "semantic": False}, direction)[0]


def _plain_question(source, direction):
    text = source["sentence"]
    if direction == "recall":
        text = re.sub(re.escape(source["target"]), lambda _: source["replacement"],
                      text, count=1, flags=re.I)
    return html.escape(text)


def _replace_basic_example(field, card, direction, removed, remaining):
    # Ordinary Basic pairs can contain just a word pair or arbitrary personal text.
    # Only replace an entire question when its original example is identifiable.
    for old in removed:
        if not old.get("replacement") or source_passage(old)[0] == source_passage(old)[1]:
            continue
        if field == _basic_question(card, old, direction):
            return _basic_question(card, remaining[0], direction)
        if field == _plain_question(old, direction):
            return _plain_question(remaining[0], direction)
    return field


def remaining_example_edits(note, card, direction):
    """Compute targeted field patches, also used to verify the post-sync result."""
    removed = [c for c in card.get("removed_contexts", ()) if _semantic_context_enabled(c, direction)]
    removed.extend(card.get("review_exclusions", ()))
    if not removed:
        return {}
    remaining = [c for c in (card.get("contexts") or [card]) if _semantic_context_enabled(c, direction)]
    if not remaining:
        raise PermanentSyncError("semantic_card_without_contexts")
    # An explicitly removed example can be re-added before the queued sync runs.
    live = {source_passage(c) for c in remaining}
    removed = [c for c in removed if source_passage(c) not in live]
    if not removed:
        return {}
    edits = {}
    for index, original in enumerate(note.fields[:2]):
        value = original
        block = payload(original, direction, answer=(index == 1))
        if block is not None:
            retained = _without_removed(block.contexts, removed, remaining)
            # A recovered side may lack the other article's example. Render it
            # in the existing note so its card ID, reviews and deck stay intact.
            if not retained:
                retained = rendered_contexts({**card, "contexts": remaining}, direction)
            value = block.with_contexts(retained)
        elif index == 0:
            value = _replace_basic_example(original, card, direction, removed, remaining)
        if value != original:
            edits[index] = value
    return edits


def remove_linked_contexts(collection, note, card, direction, previous):
    if not previous:
        return previous
    updates = remaining_example_edits(note, card, direction)
    if not updates:
        return previous
    clean = previous.get("field_hash") == field_hash(note)
    for index, field in updates.items():
        note.fields[index] = field
    collection.update_note(note)
    # Keep the previous signature when there were unrelated manual edits, so
    # subsequent ordinary updates cannot mistake them for site-owned text.
    return {**previous, "field_hash": field_hash(note)} if clean else previous
