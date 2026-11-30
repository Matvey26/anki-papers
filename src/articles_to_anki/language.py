"""Language checks shared by generated and cached vocabulary entries."""

import re


def is_russian_text(value: str) -> bool:
    # English terms and mathematical symbols may appear in an otherwise Russian explanation.
    if re.search(r"[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff]", value):
        return False
    russian_letters = len(re.findall(r"[А-Яа-яЁё]", value))
    letters = sum(char.isalpha() for char in value)
    return russian_letters > 0 and russian_letters >= 0.45 * letters
