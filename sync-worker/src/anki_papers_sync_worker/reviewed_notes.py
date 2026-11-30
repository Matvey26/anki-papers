"""Publish an approved sense review into an adopted note's owned HTML."""
from __future__ import annotations

import html
import re

from .context_identity import match_passage, rendered_passage, source_passage
from .rendering import _replace_target, reviewed_details
from .semantic_payload import payload

# The service has emitted these two detail layouts. Only replace a complete
# generated section directly after the answer script; retain later annotations.
_DETAILS = re.compile(
    r'(?:<br>• [^<>]*(?:<br>• [^<>]*)*<br><small>[^<>]*</small>'
    r'|<div class="anki-papers-sense"><b>[^<>]*</b><br>[^<>]*</div>)'
)
_REPLACEMENT = re.compile(r'<b>[^<>]*</b>')
_SINGLE_SELECTION = re.compile(r'([^<>]*)<b>([^<>]*)</b>([^<>]*)')


def _reviewed_example(item, replacement):
    example, separator, hints = item['recall'].partition('<br>')
    if len(_REPLACEMENT.findall(example)) != 1:
        return item
    russian = '<b>' + html.escape(replacement) + '</b>'
    recall = _REPLACEMENT.sub(lambda _: russian, example)
    front = item['front']
    marked = _SINGLE_SELECTION.fullmatch(front)
    if marked and _REPLACEMENT.sub(lambda _: russian, front) == recall:
        prefix, target, suffix = map(html.unescape, marked.groups())
        # Old templates sometimes selected "as" inside "Base" even though the
        # same sentence contained a standalone "as". Keep a valid selection,
        # including a later occurrence deliberately chosen by the reader.
        inside_word = re.search(r'\w$', prefix) or re.match(r'\w', suffix)
        if inside_word and target.casefold() == html.unescape(item['answer']).casefold():
            sentence = prefix + target + suffix
            if len(re.findall(r'(?<!\w)' + re.escape(target) + r'(?!\w)', sentence, re.I)) == 1:
                front = _replace_target(sentence, target, item['answer'])
                recall = _replace_target(sentence, target, russian, raw=True)
    return {**item, 'front': front, 'recall': recall + separator + hints}


def _replace_details(back, block, details):
    end = back.find('</script>', block.body_start)
    if end < 0:
        return back
    start = end + len('</script>')
    match = _DETAILS.match(back, start)
    if match is None:
        return back
    return back[:start] + details + back[match.end():]


def reviewed_examples(existing, site):
    identities = {rendered_passage(item) for item in existing}
    replacements = {}
    exact = {}
    for context in site.values():
        if not context.get('reviewed'):
            continue
        identity = source_passage(context)
        if identity in identities:
            exact.setdefault(identity, set()).add(context['replacement'])
            continue
        matches = match_passage(identity, identities)
        if len(matches) == 1:
            replacements.setdefault(next(iter(matches)), set()).add(context['replacement'])
    updated = []
    for item in existing:
        identity = rendered_passage(item)
        choices = exact.get(identity, replacements.get(identity))
        if choices and len(choices) == 1:
            # Legacy exports often clipped the source sentence differently from
            # the PDF. Keep its own sentence and distractors, updating just the
            # Russian hint inside the single bold span of the example.
            item = _reviewed_example(item, next(iter(choices)))
        updated.append(item)
    return updated


def apply_reviewed_fields(card, direction, front, back, updated):
    """Return both managed fields using their own original markup and script."""
    different = front.contexts != back.contexts
    question = front.with_contexts(updated, alternate_first=back.contexts[0] if different else None)
    answer = back.with_contexts(updated, alternate_first=front.contexts[0] if different else None)
    if direction == 'meaning' and card.get('sense_explanation_ru'):
        # Offsets in the answer shift when a reviewed replacement changes length.
        block = payload(answer, direction, answer=True)
        if block is not None:
            answer = _replace_details(answer, block, reviewed_details(card))
    return question, answer
