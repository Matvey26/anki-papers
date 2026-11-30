"""Deliver website removals to the linked AnkiWeb account, including after retries."""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass

from .errors import PermanentSyncError, RetryableSyncError
from .notes import managed_note_guid
from .removed_contexts import remaining_example_edits


@dataclass(frozen=True)
class SiteDeletion:
    id: int
    card_id: str
    last: bool
    contexts: list[dict]
    guids: dict[str, str]


def pending_deletions(db, user_id, scope):
    return [SiteDeletion(row['id'], row['site_card_id'], bool(row['delete_card']),
                         json.loads(row['removed_contexts_json']), json.loads(row['note_guids_json']))
            for row in db.execute(
                'SELECT * FROM anki_site_deletions WHERE user_id=? AND account_key=? ORDER BY id',
                (user_id, scope),
            )]


def acknowledge(db, events):
    db.executemany('DELETE FROM anki_site_deletions WHERE id=?', [(event.id,) for event in events])


def remember_inflight_link(db, user_id, scope, link):
    # A final highlight can be removed between our first remote upload and
    # the local transaction recording the newly discovered/created GUID.
    db.execute(
        """UPDATE anki_site_deletions SET note_guids_json=json_set(note_guids_json, ?, ?)
           WHERE user_id=? AND account_key=? AND site_card_id=? AND delete_card=1""",
        ('$.' + link['direction'], link['note_guid'], user_id, scope, link['site_card_id']),
    )


def _deletion_targets(collection, events):
    """Use recorded identities, or exact service ownership for an interrupted first upload."""
    targets = defaultdict(list)
    removed = defaultdict(list)
    for event in events:
        removed[event.card_id].extend(event.contexts)
    for event in events:
        if not event.last:
            continue
        for direction in ('meaning', 'recall'):
            guid = event.guids.get(direction)
            if not guid:
                guid = managed_note_guid(event.card_id, direction)
            ids = collection.db.list('SELECT id FROM notes WHERE guid=?', guid)
            if len(ids) > 1:
                raise PermanentSyncError('ambiguous_deletion_guid')
            if not ids:
                continue
            note = collection.get_note(ids[0])
            tags = {tag.casefold() for tag in note.tags}
            if 'rebuild' in tags:
                continue
            if direction not in event.guids and not {
                f'anki_papers::{event.card_id}'.casefold(), f'direction::{direction}'
            }.issubset(tags):
                continue
            targets[guid].append((note.id, removed[event.card_id]))
    return targets


def apply_site_deletions(collection, events, cards, observations):
    """Recheck ownership on each downloaded collection before applying any removal."""
    targets = _deletion_targets(collection, events)
    removed = defaultdict(list)
    for event in events:
        if not event.last:
            removed[event.card_id].extend(event.contexts)
    for link in observations:
        guid = link['note_guid']
        if not link.get('deleted_at') and guid in targets:
            # The same sense was highlighted again before this job ran. Keep
            # the adopted note, its ID and its schedule for the surviving word.
            preserved = targets.pop(guid)
            for _, contexts in preserved:
                removed[link['site_card_id']].extend(contexts)
            if link.get('context_ids_json') is not None:
                link['context_ids_json'] = '[]'
    ids = {nid for entries in targets.values() for nid, _ in entries}
    if ids:
        collection.remove_notes(sorted(ids))
    return [dict(card, removed_contexts=removed[card['id']]) if card['id'] in removed else card
            for card in cards]


def verify_deletions(collection, events, links, cards):
    live = [link for link in links if not link.get('deleted_at') and not link.get('deleted')]
    retained = {link['note_guid'] for link in live}
    if _deletion_targets(collection, events).keys() - retained:
        raise RetryableSyncError('remote_changed_during_deletion')
    by_id = {card['id']: card for card in cards if card.get('removed_contexts')}
    for link in live:
        card = by_id.get(link['site_card_id'])
        if card and remaining_example_edits(collection.get_note(link['note_id']), card, link['direction']):
            raise RetryableSyncError('remote_changed_during_deletion')
