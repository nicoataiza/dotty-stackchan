"""Find the deck a person means from what they said. Deck names are the owner's own words (nested with ``::``), and
the speech recognizer writes "C plus plus references" where the deck is ``Programming::C++::References``.

Both sides are reduced to lower-case words (accents and punctuation gone, "plus plus" and "++" the same word,
"#" read as "sharp"), then tried from strictest to loosest; the first tier with exactly one deck wins and a tier
with several asks which one:

1. the whole name, 2. the last part (the leaf), 3. the spoken words name the whole leaf and the rest is on its
path ("C plus plus references"), 4. the spoken words are all somewhere in the name, 5. a piece of the name,
6. a near miss on the leaf (one letter off, the recognizer's usual slip) when it is clearly the best.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher, get_close_matches

from .compare import normalize

FUZZY_CUTOFF = 0.8
FUZZY_MARGIN = 0.1
MAX_ASKED = 5


def words(text: str) -> list[str]:
    """Lower-case words of ``text`` as people say them: ``C++`` and "C plus plus" are the same two words."""
    t = (text or "").replace("\\:", ":")
    t = re.sub(r"\+\+|\bplus plus\b", " plusplus ", t, flags=re.I)
    t = t.replace("+", " plus ").replace("#", " sharp ").replace("&", " and ")
    return normalize(t).split()


def _leaf(name: str) -> str:
    return name.rsplit("::", 1)[-1]


def find_deck(wanted: str, rows: list[dict]) -> tuple[dict | None, str]:
    """``(row, "")`` for the one deck meant, ``(None, question)`` when several fit, ``(None, "")`` for an
    empty request, and ``(None, "I couldn't find ...")`` when nothing fits. Rows need a ``name`` key."""
    want = words(wanted)
    if not want:
        return None, ""
    full = [(r, words(r["name"]), words(_leaf(r["name"]))) for r in rows]
    wset, joined = set(want), " ".join(want)
    tiers = (
        lambda f, leaf: f == want,
        lambda f, leaf: leaf == want,
        lambda f, leaf: bool(leaf) and set(leaf) <= wset and wset <= set(f),
        lambda f, leaf: wset <= set(f),
        lambda f, leaf: joined in " ".join(f),
    )
    for test in tiers:
        hits = [r for r, f, leaf in full if test(f, leaf)]
        if len(hits) == 1:
            return hits[0], ""
        if hits:
            return None, _which(hits)
    leaves = {" ".join(leaf): r for r, _, leaf in full if leaf}
    near = get_close_matches(joined, list(leaves), n=2, cutoff=FUZZY_CUTOFF)
    if len(near) == 1:
        return leaves[near[0]], ""
    if len(near) == 2:
        gap = SequenceMatcher(None, joined, near[0]).ratio() - SequenceMatcher(None, joined, near[1]).ratio()
        if gap >= FUZZY_MARGIN:
            return leaves[near[0]], ""
        return None, _which([leaves[n] for n in near])
    return None, f"I couldn't find a deck called {wanted}."


def _which(hits: list[dict]) -> str:
    return "Which one: " + ", ".join(r["name"].replace("::", " then ") for r in hits[:MAX_ASKED]) + "?"
