from __future__ import annotations

import gzip
import struct
from pathlib import Path

from articles_to_anki.quick_dictionary import StarDictDictionary, parse_entry


def write_dictionary(directory: Path, entries: list[tuple[str, str]]) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    index = bytearray()
    data = bytearray()
    for word, definition in entries:
        encoded = definition.encode()
        index.extend(word.encode() + b"\0" + struct.pack(">II", len(data), len(encoded)))
        data.extend(encoded)
    with gzip.open(directory / "eng-rus.idx.gz", "wb") as output:
        output.write(index)
    (directory / "eng-rus.dict").write_bytes(data)


def test_stardict_lookup_groups_parts_of_speech_and_removes_stress(tmp_path: Path) -> None:
    write_dictionary(
        tmp_path,
        [
            (
                "paper",
                '<div><div><font class="grammar">noun</font></div>'
                "A material.<ol><li><div>бума́га</div></li>"
                "<li><div>докуме́нт</div></li></ol></div>",
            ),
            (
                "paper",
                '<div><div><font class="grammar">verb</font></div>'
                "<div>окле́ивать бума́гой</div></div>",
            ),
        ],
    )

    dictionary = StarDictDictionary.load(tmp_path)

    assert dictionary is not None
    assert dictionary.lookup("paper") == [
        {"part_of_speech": "сущ.", "translations": ["бумага", "документ"]},
        {"part_of_speech": "гл.", "translations": ["оклеивать бумагой"]},
    ]


def test_stardict_lookup_matches_casefolded_exact_word(
    tmp_path: Path,
) -> None:
    write_dictionary(
        tmp_path,
        [
            (
                "acquire",
                '<div><div><font class="grammar">verb</font></div>'
                "<div>приобретать</div></div>",
            ),
        ],
    )
    dictionary = StarDictDictionary.load(tmp_path)

    assert dictionary is not None
    assert dictionary.lookup("Acquire")[0]["translations"] == ["приобретать"]
    assert dictionary.lookup("acquired") == []


def test_stardict_lookup_aggregates_translations_across_lemma_sources(
    tmp_path: Path,
) -> None:
    write_dictionary(
        tmp_path,
        [
            (
                "acquire",
                '<div><div><font class="grammar">verb</font></div>'
                "<div>приобретать</div><div>добывать</div></div>",
            ),
            (
                "obtain",
                '<div><div><font class="grammar">verb</font></div>'
                "<div>добывать</div><div>получать</div></div>",
            ),
        ],
    )
    dictionary = StarDictDictionary.load(tmp_path)

    assert dictionary is not None
    assert dictionary.lookup("acquired", lemmas=["acquire", "obtain"]) == [
        {"part_of_speech": "гл.", "translations": ["приобретать", "добывать", "получать"]}
    ]


def test_parse_entry_cleans_wiktionary_links_without_losing_short_i() -> None:
    assert parse_entry(
        '<div><font class="grammar">adjective</font></div>'
        "<div>[[бума́жный]]</div><div>[[скорый|ско́рый]]</div>"
    ) == ("прил.", ["бумажный", "скорый"])


def test_browser_package_preserves_senses_exceptions_and_competing_lemmas(tmp_path: Path) -> None:
    import hashlib
    import json

    from articles_to_anki.dictionary_bundle import build_package

    source = tmp_path / "dictionary"
    wordnet = tmp_path / "wordnet"
    wordnet.mkdir()
    for name in ("noun", "verb", "adj", "adv"):
        (wordnet / f"index.{name}").write_text("")
        (wordnet / f"{name}.exc").write_text("")
    (wordnet / "index.noun").write_text("child n\naxe n\nax n\naxis n\n")
    (wordnet / "index.verb").write_text("see v\ngo v\nwrite v\n")
    (wordnet / "noun.exc").write_text("children child\naxes ax axis\n")
    (wordnet / "verb.exc").write_text("saw see\nwent go\nwritten write\n")
    (wordnet / "LICENSE").write_text("WordNet notice")
    entries = [
        ("saw", "noun", "пила"), ("see", "verb", "видеть"), ("child", "noun", "ребёнок"),
        ("axe", "noun", "топор"), ("ax", "noun", "колун"), ("axis", "noun", "ось"),
        ("go", "verb", "идти"), ("write", "verb", "писать"), ("rule out", "verb", "исключать"),
    ]
    write_dictionary(source, [
        (word, f'<div><font class="grammar">{pos}</font><ol><li>A gloss.<div>{ru}</div></li></ol></div>')
        for word, pos, ru in entries
    ])
    (source / "eng-rus.ifo").write_text("FreeDict/WikDict source")
    (source / "COPYING").write_text("FreeDict license")
    output = tmp_path / "browser"
    path = build_package(source, wordnet, output)
    payload = path.read_bytes()
    manifest = json.loads((path.parent / "manifest.json").read_text())
    assert manifest == {"format": 1, "revision": hashlib.sha256(payload).hexdigest(), "bytes": len(payload)}
    data = json.loads(gzip.decompress(payload))

    def lookup(word):
        return data["articles"][data["words"][word]]

    assert lookup("goes") == lookup("went") == lookup("go")
    assert lookup("written") == lookup("writing") == lookup("write")
    assert lookup("children") == lookup("child")
    assert lookup("axes")[0]["translations"] == ["колун", "ось"]
    assert [g["part_of_speech"] for g in lookup("saw")] == ["сущ.", "гл."]
    assert lookup("rule out")[0]["senses"] == [{"gloss": "A gloss.", "translations": ["исключать"]}]
    assert data["folds"]["ß"] == "ss"
    assert data["credits"]["wordnet"] == "WordNet notice"
    assert build_package(source, wordnet, output) == path
