"""Reconcile, tag, and update managed notes in an open collection."""
from __future__ import annotations

import hashlib
from typing import Any

from .adopted_contexts import extend_adopted
from .errors import PermanentSyncError
from .note_matching import NoteIndex, field_hash, site_evidence
from .removed_contexts import remove_linked_contexts
from .rendering import _card_sides

MANAGED_NOTETYPE_NAME = "Anki Papers"
SEMANTIC_NOTETYPE_NAME = "Anki Papers Semantic"


def managed_note_guid(card_id: str, direction: str) -> str:
    from anki.utils import base91

    digest = hashlib.sha256(f"{card_id}:{direction}".encode()).digest()
    return base91(int.from_bytes(digest[:8], "big"))


class NoteReconciler:
    def _reconcile_and_add(
        self,
        collection: Any,
        cards: list[dict[str, Any]],
        deck_id: int,
        known_links: list[dict[str, Any]] | None,
    ) -> tuple[list[dict[str, Any]], int, int, int]:
        links, existing, missing = self._reconcile(
            collection, cards, add=True, deck_id=deck_id, known_links=known_links
        )
        return links, existing, missing, missing

    def _reconcile(
        self,
        collection: Any,
        cards: list[dict[str, Any]],
        *,
        add: bool,
        deck_id: int | None,
        known_links: list[dict[str, Any]] | None,
    ) -> tuple[list[dict[str, Any]], int, int]:
        links, existing, missing = [], 0, 0
        history = {(row["site_card_id"], row["direction"]): row for row in known_links or []}
        # Reserve known identities before matching unlinked cards, regardless of creation order.
        owners = {row["note_guid"]: key for key, row in history.items() if not row.get("deleted_at")}
        claimed: set[int] = {0}  # sentinel for a suppressed identity or preselection match
        index = NoteIndex(collection, deck_id)
        resolved = {}
        by_card = {card["id"]: card for card in cards}
        for (card_id, side), row in history.items():
            if card_id not in by_card:
                continue
            note = None if row.get("deleted_at") else self._linked_note(collection, row)
            resolved[card_id, side] = note
            # Reserve the site's evidence even if its remote counterpart was
            # deleted or edited beyond recognition. Duplicate local IDs must not
            # recreate that direction merely because they are processed first.
            index.index(int(note.id) if note else 0, side, site_evidence(by_card[card_id], side))
        for card in cards:
            directions = ("meaning", "recall")
            evidence_by_direction = {side: site_evidence(card, side) for side in directions}
            # Snapshot candidates before adding either side. On first adoption a
            # missing partner may have been deliberately removed in Anki.
            prior = {
                side: bool(history.get((card["id"], side)) or
                           index.candidates(card["id"], side, evidence_by_direction[side]))
                for side in directions
            }
            for direction in directions:
                key = card["id"], direction
                previous = history.get(key)
                evidence = evidence_by_direction[direction]
                if previous:
                    if previous.get("deleted_at"):
                        continue
                    note = resolved[key]
                    if note is None:
                        links.append({**previous, "deleted": True})
                        continue
                else:
                    candidates = index.candidates(card["id"], direction, evidence)
                    # Existing duplicates, or a sense already owned by another site
                    # card: do not choose an arbitrary note and do not add another.
                    if len(candidates) > 1 or claimed.intersection(candidates):
                        continue
                    if not candidates and any(prior.values()):
                        continue
                    note = collection.get_note(next(iter(candidates))) if candidates else None
                    if note and owners.get(str(note.guid), key) != key:
                        continue
                if note is None:
                    missing += 1
                    if not add:
                        # Model the added note for subsequent cards in this same preview.
                        synthetic_id = -missing
                        claimed.add(synthetic_id)
                        index.index(synthetic_id, direction, evidence)
                        continue
                    if deck_id is None:
                        raise PermanentSyncError("deck_not_selected")
                    note = self._add_note(collection, card, direction, deck_id)
                else:
                    existing += 1
                if add and (card.get("removed_contexts") or card.get("review_exclusions")):
                    previous = remove_linked_contexts(collection, note, card, direction, previous)
                old_hash = previous.get("field_hash") if previous else None
                signature = baseline = None
                adopted = extend_adopted(collection, note, card, direction, previous or {}, add)
                if adopted is not None:
                    signature, baseline = adopted
                elif self._may_edit(note, card["id"]):
                    signature = self._reconcile_fields(collection, card, direction, note, old_hash, add)
                    if add:
                        self._ensure_sync_tags(collection, note, card["id"], direction)
                claimed.add(int(note.id))
                index.index(int(note.id), direction, evidence)
                links.append({
                    "site_card_id": card["id"], "direction": direction,
                    "note_id": int(note.id), "note_guid": str(note.guid), "field_hash": signature,
                    "context_ids_json": baseline,
                })
        return links, existing, missing

    @staticmethod
    def _linked_note(collection, link):
        # Numeric IDs can be reused or remapped across a full download. A durable
        # GUID identifies the same note even if the user edited its fields/tags.
        ids = collection.db.list("SELECT id FROM notes WHERE guid=?", link["note_guid"])
        if len(ids) != 1:
            return None
        note = collection.get_note(ids[0])
        return None if any(tag.casefold() == "rebuild" for tag in note.tags) else note

    @staticmethod
    def _may_edit(note, card_id):
        tags = {tag.casefold() for tag in note.tags}
        keys = {tag for tag in tags if tag.startswith("anki_papers::")}
        if keys:
            return keys == {f"anki_papers::{card_id}".casefold()}
        return (any(tag.startswith("article::") for tag in tags) and
                any(tag.startswith(("card::", "direction::")) for tag in tags))

    @staticmethod
    def _reconcile_fields(collection, card, direction, note, old_hash, add):
        if not card.get("semantic"):
            return None
        expected = list(_card_sides(card, direction))
        if list(note.fields[:2]) == expected:
            return field_hash(note)
        if old_hash and field_hash(note) == old_hash and add:
            NoteReconciler._update_semantic_note(collection, note, card, direction)
            return field_hash(note)
        # Adopted notes may have richer contexts or manual edits. Keep them intact.
        return old_hash

    def _find_note(self, collection, card, direction, used_note_ids):
        index = NoteIndex(collection, None)
        candidates = index.candidates(card["id"], direction, site_evidence(card, direction))
        if len(candidates) == 1 and not used_note_ids.intersection(candidates):
            return collection.get_note(next(iter(candidates)))
        return None

    @staticmethod
    def _ensure_sync_tags(collection: Any, note: Any, card_id: str, direction: str) -> None:
        """Make a reconciled legacy note identifiable without changing its content or schedule."""
        required = (f"anki_papers::{card_id}", f"direction::{direction}")
        current = list(note.tags)
        if all(tag in current for tag in required):
            return
        note.tags = [*current, *(tag for tag in required if tag not in current)]
        collection.update_note(note)

    @staticmethod
    def _add_note(collection: Any, card: dict[str, Any], direction: str, deck_id: int) -> Any:
        from anki.decks import DeckId

        notetype = (
            NoteReconciler._semantic_notetype(collection)
            if card.get("semantic")
            else NoteReconciler._managed_notetype(collection)
        )
        note = collection.new_note(notetype)
        note.guid = managed_note_guid(card["id"], direction)
        front, back = _card_sides(card, direction)
        note.fields[0] = front
        note.fields[1] = back
        note.tags = [f"anki_papers::{card['id']}", f"direction::{direction}"]
        collection.add_note(note, DeckId(deck_id))
        return note

    @staticmethod
    def _update_semantic_note(collection: Any, note: Any, card: dict[str, Any], direction: str) -> None:
        front, back = _card_sides(card, direction)
        if list(note.fields[:2]) == [front, back]:
            return
        note.fields[0] = front
        note.fields[1] = back
        collection.update_note(note)

    @staticmethod
    def _managed_notetype(collection: Any) -> Any:
        notetype = collection.models.by_name(MANAGED_NOTETYPE_NAME)
        if notetype is not None:
            field_names = [field["name"] for field in notetype["flds"]]
            if field_names[:2] != ["Front", "Back"] or not notetype["tmpls"]:
                raise PermanentSyncError("managed_notetype_invalid")
            return notetype

        notetype = collection.models.new(MANAGED_NOTETYPE_NAME)
        collection.models.add_field(notetype, collection.models.new_field("Front"))
        collection.models.add_field(notetype, collection.models.new_field("Back"))
        template = collection.models.new_template("Card 1")
        template["qfmt"] = "{{Front}}"
        template["afmt"] = '{{FrontSide}}<hr id="answer">{{Back}}'
        collection.models.add_template(notetype, template)
        collection.models.add(notetype)
        return notetype

    @staticmethod
    def _semantic_notetype(collection: Any) -> Any:
        notetype = collection.models.by_name(SEMANTIC_NOTETYPE_NAME)
        if notetype is not None:
            names = [field["name"] for field in notetype["flds"]]
            if names[:2] != ["Front", "Back"] or not notetype["tmpls"]:
                raise PermanentSyncError("semantic_notetype_invalid")
            return notetype
        notetype = collection.models.new(SEMANTIC_NOTETYPE_NAME)
        collection.models.add_field(notetype, collection.models.new_field("Front"))
        collection.models.add_field(notetype, collection.models.new_field("Back"))
        template = collection.models.new_template("Card 1")
        template["qfmt"] = "{{Front}}"
        template["afmt"] = '{{FrontSide}}<hr id="answer">{{Back}}'
        collection.models.add_template(notetype, template)
        collection.models.add(notetype)
        return notetype
