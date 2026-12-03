"""Compile the pinned bilingual dictionary and inflected forms for browser lookup."""
from __future__ import annotations

import gzip
import hashlib
import json
from collections import defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

from nltk.corpus.reader.wordnet import WordNetCorpusReader

from articles_to_anki.cards.text import is_selectable_target, normalize_selected_text
from articles_to_anki.quick_dictionary import StarDictDictionary


def inflected_forms(headwords: set[str], wordnet: Path) -> dict[str, list[str]]:
    """Invert WordNet's one-step _morphy rules, retaining its POS and rule order."""
    forms: dict[str, list[str]] = defaultdict(list)
    for pos, name in (("n", "noun"), ("v", "verb"), ("a", "adj"), ("r", "adv")):
        with (wordnet / f"index.{name}").open(encoding="utf-8") as index:
            bases = headwords.intersection(
                line.split(" ", 1)[0] for line in index if not line.startswith(" ")
            )
        exceptions = {}
        for line in (wordnet / f"{name}.exc").read_text(encoding="utf-8").splitlines():
            form, *lemmas = line.split()
            exceptions[form] = lemmas
        for form, lemmas in exceptions.items():
            for lemma in lemmas:
                if lemma in bases and lemma != form and lemma not in forms[form]:
                    forms[form].append(lemma)
        for suffix, ending in WordNetCorpusReader.MORPHOLOGICAL_SUBSTITUTIONS[pos]:
            for lemma in bases:
                if lemma.endswith(ending):
                    stem = lemma.removesuffix(ending)
                    form = stem + suffix
                    if form not in exceptions and lemma not in forms[form]:
                        forms[form].append(lemma)
    return forms


def build_package(source: Path, wordnet: Path, output: Path) -> Path:
    dictionary = StarDictDictionary.load(source)
    if dictionary is None:
        raise ValueError(f"Missing dictionary in {source}")
    forms = inflected_forms(set(dictionary.entries), wordnet)
    words: dict[str, int] = {}
    articles = []
    article_ids: dict[str, int] = {}
    for word in sorted(dictionary.entries.keys() | forms.keys()):
        if not is_selectable_target(word) or normalize_selected_text(word) != word:
            continue
        groups = dictionary.lookup(word, lemmas=forms.get(word, ()))
        if not groups:
            continue
        encoded = json.dumps(groups, ensure_ascii=False, separators=(",", ":"))
        if encoded not in article_ids:
            article_ids[encoded] = len(articles)
            articles.append(groups)
        words[word] = article_ids[encoded]

    if not articles:
        raise ValueError("Bilingual dictionary contains no translations")
    package = {
        "format": 1,
        "words": words,
        "articles": articles,
        # JS lowercasing covers ASCII; Python casefold also maps e.g. ß to ss.
        "folds": {
            char: char.casefold()
            for char in map(chr, range(0x110000))
            if char == char.lower() and char != char.casefold()
        },
        "credits": {
            "source": (source / "eng-rus.ifo").read_text(encoding="utf-8"),
            "adaptation": "FreeDict/WikDict formatted and indexed for Anki Papers, CC BY-SA 3.0.",
            "license": (source / "COPYING").read_text(encoding="utf-8"),
            "wordnet": (wordnet / "LICENSE").read_text(encoding="utf-8"),
        },
    }
    content = json.dumps(package, ensure_ascii=False, separators=(",", ":")).encode()
    compressed = gzip.compress(content, compresslevel=6, mtime=0)
    revision = hashlib.sha256(compressed).hexdigest()
    directory = output / "v1"
    directory.mkdir(parents=True, exist_ok=True)
    bundle = directory / f"{revision}.gz"
    manifest = {"format": 1, "revision": revision, "bytes": len(compressed)}
    with TemporaryDirectory(dir=directory) as staging:
        package_file = Path(staging) / bundle.name
        manifest_file = Path(staging) / "manifest.json"
        package_file.write_bytes(compressed)
        manifest_file.write_text(json.dumps(manifest), encoding="utf-8")
        package_file.replace(bundle)
        manifest_file.replace(directory / "manifest.json")
    return bundle
