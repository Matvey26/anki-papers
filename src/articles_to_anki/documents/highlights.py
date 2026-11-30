"""documents / highlights."""
from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

from articles_to_anki.documents.highlight_deletions import delete_highlight_rows


def clean_highlight_rects(value: Any) -> list[dict[str, float]]:
    if not isinstance(value, list) or not value or len(value) > 16:
        raise ValueError("Expected 1-16 rectangles")
    cleaned: list[dict[str, float]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Rectangle must be an object")
        rectangle = {name: round(float(item[name]), 3) for name in ("x1", "y1", "x2", "y2")}
        if not all(math.isfinite(number) and abs(number) <= 100_000 for number in rectangle.values()):
            raise ValueError("Rectangle coordinate is out of range")
        if rectangle["x2"] <= rectangle["x1"] or rectangle["y2"] <= rectangle["y1"]:
            raise ValueError("Rectangle is empty")
        cleaned.append(rectangle)
    return cleaned


def highlight_rects_match(
    first: list[dict[str, float]],
    second: list[dict[str, float]],
    *,
    minimum_overlap: float = 0.60,
) -> bool:
    first_area = sum(
        (rectangle["x2"] - rectangle["x1"])
        * (rectangle["y2"] - rectangle["y1"])
        for rectangle in first
    )
    second_area = sum(
        (rectangle["x2"] - rectangle["x1"])
        * (rectangle["y2"] - rectangle["y1"])
        for rectangle in second
    )
    smaller_area = min(first_area, second_area)
    if smaller_area <= 0:
        return False
    intersection = 0.0
    for left in first:
        for right in second:
            width = max(0.0, min(left["x2"], right["x2"]) - max(left["x1"], right["x1"]))
            height = max(0.0, min(left["y2"], right["y2"]) - max(left["y1"], right["y1"]))
            intersection += width * height
    return intersection / smaller_area >= minimum_overlap


def highlight_json(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "target": row["target"],
        "sentence": row["sentence"],
        "page": row["page"],
        "rects": json.loads(row["rects_json"]),
        "translations": json.loads(row["translations_json"]),
        "replacement": row["replacement"],
        "alternatives": json.loads(row["alternatives_json"]),
        "status": row["status"],
        "error": row["error"],
        "source": row["source"],
    }


def discard_pending_highlight(database: sqlite3.Connection, row: sqlite3.Row, *, user_id: int) -> None:
    # Roll back any partial card insert before checking another worker's result.
    database.rollback()
    database.execute("BEGIN IMMEDIATE")
    current = database.execute(
        "SELECT * FROM highlights WHERE id = ? AND user_id = ? AND status = 'pending'",
        (row["id"], user_id),
    ).fetchone()
    if current is not None:
        delete_highlight_rows(database, [current], user_id=user_id)
    database.commit()
