from __future__ import annotations

import gzip
import html
import re
import struct
from collections import defaultdict
from collections.abc import Iterable
from html.parser import HTMLParser
from pathlib import Path

_GRAMMAR_RE = re.compile(
    r'<font\s+[^>]*class=["\']grammar["\'][^>]*>([^<]+)</font>', re.IGNORECASE
)
_LEAF_DIV_RE = re.compile(r"<div>([^<>]*)</div>", re.IGNORECASE)
_WIKI_LINK_RE = re.compile(r"\[\[(?:[^]|]+\|)?([^]]+)]]")
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")

PARTS_OF_SPEECH = {
    "noun": "сущ.",
    "verb": "гл.",
    "adjective": "прил.",
    "adverb": "нареч.",
    "pronoun": "мест.",
    "preposition": "предл.",
    "conjunction": "союз",
    "interjection": "межд.",
    "numeral": "числ.",
    "article": "артикль",
    "determiner": "опред.",
    "proper noun": "имя собств.",
}


class StarDictDictionary:
    """Small read-only StarDict reader for local quick translation."""

    def __init__(
        self,
        data_path: Path,
        entries: dict[str, list[tuple[int, int]]],
    ) -> None:
        self.data_path = data_path
        self.entries = entries

    @classmethod
    def load(cls, directory: Path) -> StarDictDictionary | None:
        index_path = directory / "eng-rus.idx.gz"
        data_path = directory / "eng-rus.dict"
        if not index_path.is_file() or not data_path.is_file():
            return None

        with gzip.open(index_path, "rb") as index:
            raw_index = index.read()
        entries: dict[str, list[tuple[int, int]]] = defaultdict(list)
        position = 0
        while position < len(raw_index):
            word_end = raw_index.find(b"\0", position)
            if word_end < 0 or word_end + 9 > len(raw_index):
                raise ValueError("Invalid StarDict index")
            word = raw_index[position:word_end].decode("utf-8").casefold()
            offset, size = struct.unpack(">II", raw_index[word_end + 1 : word_end + 9])
            entries[word].append((offset, size))
            position = word_end + 9
        return cls(data_path, dict(entries))

    def lookup(
        self, query: str, *, lemmas: Iterable[str] = (), limit: int = 6
    ) -> list[dict[str, object]]:
        key = query.casefold().strip(" -'")
        keys = [key, *lemmas]

        senses: dict[str, list[dict]] = defaultdict(list)
        groups: dict[str, list[str]] = {}
        with self.data_path.open("rb") as dictionary:
            for key in keys:
                offsets = self.entries.get(key)
                if not offsets:
                    continue
                for offset, size in offsets:
                    dictionary.seek(offset)
                    entry = dictionary.read(size).decode("utf-8")
                    part_of_speech, translations, entry_senses = _read_article(key, entry)
                    if not translations:
                        continue
                    for sense in entry_senses:
                        if sense not in senses[part_of_speech]:
                            senses[part_of_speech].append(sense)
                    values = groups.setdefault(part_of_speech, [])
                    seen = {value.casefold() for value in values}
                    for translation in translations:
                        if len(values) >= limit:
                            break
                        if translation.casefold() not in seen:
                            values.append(translation)
                            seen.add(translation.casefold())
        return [
            {
                "part_of_speech": part_of_speech,
                "translations": translations,
                **({"senses": senses[part_of_speech]} if senses[part_of_speech] else {}),
            }
            for part_of_speech, translations in groups.items()
        ]


def parse_entry(entry: str) -> tuple[str, list[str]]:
    grammar = _GRAMMAR_RE.search(entry)
    raw_part = html.unescape(grammar.group(1)).strip().casefold() if grammar else ""
    part_of_speech = PARTS_OF_SPEECH.get(raw_part, raw_part)
    translations: list[str] = []
    seen: set[str] = set()
    for raw_value in _LEAF_DIV_RE.findall(entry):
        value = clean_translation(html.unescape(raw_value))
        key = value.casefold()
        if value and _CYRILLIC_RE.search(value) and key not in seen:
            translations.append(value)
            seen.add(key)
    return part_of_speech, translations


def clean_translation(text: str) -> str:
    value = _WIKI_LINK_RE.sub(r"\1", text).replace("\u0301", "")
    return " ".join(value.split()).strip(" ,;")


def _read_article(headword: str, entry: str) -> tuple[str, list[str], list[dict]]:
    part, translations = parse_entry(entry)
    # FreeDict/WikDict 2025.11.23 lists the shared preposition as an alternative
    # and pairs these fragments with the unrelated archaic sense of “consist”.
    if headword == "consist" and part == "гл." and set(translations) == {"из", "складываться", "состоять"}:
        phrases = ["складываться из", "состоять из"]
        return part, phrases, [{"gloss": "To be made up of parts.", "translations": phrases}]
    parser = _SenseParser()
    parser.feed(entry)
    return part, translations, parser.senses


class _SenseParser(HTMLParser):
    """A top-level list item pairs an English gloss with Russian translation divs."""

    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.in_sense = False
        self.in_translation = False
        self.gloss: list[str] = []
        self.words: list[str] = []
        self.translation: list[str] = []
        self.senses: list[dict] = []

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "ol":
            self.depth += 1
        elif tag == "li" and self.depth == 1:
            self.in_sense = True
            self.gloss = []
            self.words = []
        elif self.in_sense and tag == "div":
            self.in_translation = True
            self.translation = []
        elif self.in_sense and tag == "li":
            self.gloss.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "ol":
            self.depth -= 1
        elif tag == "div" and self.in_translation:
            self.in_translation = False
            word = clean_translation("".join(self.translation))
            if _CYRILLIC_RE.search(word) and word not in self.words:
                self.words.append(word)
        elif tag == "li" and self.depth == 1:
            gloss = " ".join("".join(self.gloss).split())
            if gloss and self.words:
                self.senses.append({"gloss": gloss, "translations": self.words})
            self.in_sense = False

    def handle_data(self, data: str) -> None:
        if self.in_sense:
            (self.translation if self.in_translation else self.gloss).append(data)
