"""Deterministic checks over a model answer (Stage 6.7.1).

Pure functions: no I/O, no exceptions, no model-specific knowledge —
the caller turns a violation into a repair instruction, these functions
only say what is wrong. They catch what the response schema cannot:
leaked prompt scaffolding, looped repetition and (for the chat, behind
a flag) answers written in the learner's native script.
"""

import re

_WHITESPACE = re.compile(r"\s+")
#: Sentences end on these (or a line break); commas do not split — a
#: repeated clause inside one sentence is not a loop.
_SEGMENTS = re.compile(r"[.!?…\n]+")
_CYRILLIC = re.compile(r"[а-яё]", re.IGNORECASE)
_LATIN = re.compile(r"[a-z]", re.IGNORECASE)


def contains_scaffolding(text: str, markers: tuple[str, ...]) -> bool:
    """True when any scaffolding marker appears in the text.

    Case-insensitive on purpose: a model paraphrasing the prompt in
    lowercase leaks just the same.
    """
    lowered = text.casefold()
    return any(marker.casefold() in lowered for marker in markers)


def find_repetition(text: str, *, min_chars: int = 30, repeats: int = 3) -> bool:
    """True when a sentence or line (normalized) repeats enough times.

    Only segments of ``min_chars`` normalized characters or longer
    count: a recurring greeting is not a loop.
    """
    counts: dict[str, int] = {}
    for segment in _SEGMENTS.split(text):
        key = _WHITESPACE.sub(" ", segment).strip().casefold()
        if len(key) < min_chars:
            continue
        counts[key] = counts.get(key, 0) + 1
        if counts[key] >= repeats:
            return True
    return False


def native_script_share(text: str) -> float | None:
    """The Cyrillic share of all Cyrillic+Latin letters; None without any.

    Digits, punctuation and emoji are ignored: they say nothing about
    the script. A share above the guard's threshold means the answer is
    mostly in the learner's native script.
    """
    cyrillic = len(_CYRILLIC.findall(text))
    latin = len(_LATIN.findall(text))
    total = cyrillic + latin
    if total == 0:
        return None
    return cyrillic / total
