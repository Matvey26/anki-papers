"""Apply observed AnkiWeb deletions to the corresponding source highlights in a rebuild."""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict

from articles_to_anki.cards.rendering import semantic_card_rows

SIDES = ("meaning", "recall")


class NoRebuildDirections(ValueError):
    """Every usable direction was explicitly removed from the active Anki account."""


def deleted_highlight_directions(db: sqlite3.Connection, user_id: int) -> dict[str, set[str]]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='anki_sync_history'").fetchone():
        return {}  # Older offline databases have no observed deletions.
    rows = db.execute(
        """SELECT s.direction, c.id, c.contexts_json FROM anki_sync_history s
           JOIN anki_accounts a ON a.user_id=s.user_id AND a.account_key=s.account_key
           JOIN cards c ON c.id=s.site_card_id AND c.user_id=s.user_id
           WHERE s.user_id=? AND s.deleted_at IS NOT NULL""", (user_id,)
    ).fetchall()
    if not rows:
        return {}
    owners = dict(db.execute(
        """SELECT ch.highlight_id,ch.card_id FROM card_highlights ch
           JOIN highlights h ON h.id=ch.highlight_id WHERE h.user_id=?""", (user_id,)
    ))
    by_card = defaultdict(set)
    for hid, cid in owners.items():
        by_card[cid].add(hid)
    blocked = defaultdict(set)
    for direction, cid, raw in rows:
        ids = set(by_card[cid])
        # Legacy semantic rows can explicitly name a highlight before a
        # card_highlights link exists. A newer explicit owner takes precedence.
        for context in json.loads(raw or "[]"):
            hid = context.get("id")
            if hid and context.get("source") in {"user_pdf", "reader", "pdf_import"} and hid not in owners:
                ids.add(hid)
        for hid in ids:
            blocked[hid].add(direction)
    return blocked


def rebuild_rows(card: dict, blocked: dict[str, set[str]]) -> list[dict]:
    if not blocked:
        return semantic_card_rows(card)
    contexts = json.loads(card["contexts_json"])
    sources = [c for c in contexts if c.get("source") == "user_pdf"]
    provided = set()
    for context in sources:
        origins = context.get("highlight_ids", [context["id"]])
        allowed = [side for side in SIDES if any(side not in blocked.get(hid, ()) for hid in origins)]
        context["directions"] = allowed
        provided.update(allowed)
    contexts = [c for c in contexts if c.get("directions") != []]
    if not provided:
        return []
    return semantic_card_rows(
        {**card, "contexts_json": json.dumps(contexts, ensure_ascii=False)},
        directions=[side for side in SIDES if side in provided],
    )
