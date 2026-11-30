"""Identify the selected passage in legacy exports and current semantic payloads."""
from __future__ import annotations

import html
import re

from .note_matching import Markup, normalized


def source_passage(item):
    return normalized(item["target"]), normalized(item["sentence"])


def rendered_passage(item):
    return normalized(html.unescape(item["answer"])), normalized("".join(Markup(item["front"]).text))


def excerpt_windows(target, sentence):
    # Older PDF readers and exports clipped the same sentence at different offsets.
    for match in re.finditer(r"(?<!\w)" + re.escape(target) + r"(?!\w)", sentence):
        left = sentence[max(0, match.start() - 24):match.start()]
        right = sentence[match.end():match.end() + 24]
        if len(left) == len(right) == 24:
            yield target, left, right


def overlapping_selection(target, other):
    short, long = sorted((target, other), key=len)
    return bool(short) and f" {short} " in f" {long} "


def match_passage(source, available):
    """Prefer exact evidence, then a bounded selection or an unambiguous excerpt."""
    if source in available:
        return {source}
    target, sentence = source
    same_sentence = {p for p in available if p[1] == sentence and overlapping_selection(target, p[0])}
    if same_sentence:
        return same_sentence
    windows = set(excerpt_windows(target, sentence))
    return {p for p in available if p[0] == target and windows.intersection(excerpt_windows(*p))}
