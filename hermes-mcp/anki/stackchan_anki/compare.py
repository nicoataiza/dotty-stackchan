"""A comparison aid for judging a spoken answer. It never decides: the model does.

``compare(given, expected)`` normalises both sides (case, punctuation, Latin accents, spacing) and returns
plain facts: the normalised texts, whether they match, a 0..1 similarity, the expected words that are
missing, and a coarse ``hint`` (none, exact, close, partial, different, unknown). Speech recognition and
synonyms are the model's business, so the thresholds are deliberately loose and the hint is only a hint.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import Iterable

CLOSE = 0.85
PARTIAL = 0.5
MAX_VARIANTS = 8
MAX_SHOWN = 200
MAX_MISSING = 8
_PARENS = re.compile(r"\([^)]*\)|\[[^\]]*\]")
_SEGMENTS = re.compile(r"\s*[;/|\n]\s*")


def normalize(text: str) -> str:
    """Casefolded, punctuation-free, single-spaced; accents are removed from Latin letters only."""
    out: list[str] = []
    for ch in unicodedata.normalize("NFKD", text or ""):
        if unicodedata.combining(ch) and out and unicodedata.name(out[-1], "").startswith("LATIN"):
            continue
        out.append(ch)
    folded = unicodedata.normalize("NFC", "".join(out)).casefold()
    # letters, digits and combining marks (needed in Devanagari, Thai, ...) stay; everything else is a space
    return " ".join("".join(c if c.isalnum() or unicodedata.category(c)[0] == "M" else " " for c in folded).split())


def variants(expected: Iterable[str]) -> list[str]:
    """Acceptable forms of the expected answer: whole, without parentheses, and each ``;``/``/`` part."""
    seen: dict[str, None] = {}
    for text in expected:
        for form in (text, _PARENS.sub(" ", text), *_SEGMENTS.split(_PARENS.sub(" ", text))):
            norm = normalize(form)
            if norm:
                seen.setdefault(norm)
    return list(seen)[:MAX_VARIANTS]


def _phrase_in(needle: str, haystack: str) -> bool:
    return f" {needle} " in f" {haystack} "


def compare(given: str, expected: Iterable[str]) -> dict:
    """Facts about ``given`` against the acceptable ``expected`` strings (best variant wins)."""
    got = normalize(given)
    options = variants(expected)
    base = {"given": got[:MAX_SHOWN], "expected": [o[:MAX_SHOWN] for o in options]}
    if not got:
        return {**base, "hint": "none", "similarity": 0.0, "exact": False, "contains_expected": False,
                "missing_words": []}
    if not options:
        return {**base, "hint": "unknown", "similarity": 0.0, "exact": False, "contains_expected": False,
                "missing_words": []}
    got_words = set(got.split())

    def score(option: str) -> tuple[float, float]:
        words = option.split()
        recall = sum(w in got_words for w in words) / len(words)
        return SequenceMatcher(None, got, option).ratio(), recall

    best = max(options, key=lambda o: score(o))
    ratio, recall = score(best)
    exact = got in options
    contains = any(_phrase_in(o, got) for o in options)
    same_words = any(sorted(o.split()) == sorted(got.split()) for o in options)
    if exact:
        hint = "exact"
    elif contains or same_words or ratio >= CLOSE:
        hint = "close"
    elif ratio >= PARTIAL or recall >= PARTIAL:
        hint = "partial"
    else:
        hint = "different"
    missing = [w for w in best.split() if w not in got_words][:MAX_MISSING]
    return {**base, "hint": hint, "similarity": round(ratio, 2), "exact": exact,
            "contains_expected": contains, "missing_words": missing}
