"""Clause-level TTS chunking for LocalPiper (pure functions, no xiaozhi imports).

The first chunk of a reply is what the user waits for, so it ends at the first
clause mark (`, ; : -` dash, CJK equivalents) once at least MIN_CLAUSE_WORDS words
precede it. If no such mark exists the first chunk falls back to the first sentence
end. Every later chunk is one sentence. Mounted into the xiaozhi image as
core/providers/tts/piper_clause_chunker.py (see deploy/pi/compose.yml).

AI-drafted (Claude Sonnet 5.5); human review pending.
"""

MIN_CLAUSE_WORDS = 3
SENTENCE_MARKS = frozenset(".!?…。！？")
CLAUSE_MARKS = frozenset(",;:—，、；：")
# ASCII marks that also appear inside numbers, times and abbreviations ("3.5", "12:30",
# "1,000"): they only count when whitespace follows, so a mark at the very end of a
# streamed buffer waits for the next token.
_NEEDS_SPACE_AFTER = frozenset(".,:")
_ABBREVIATIONS = frozenset({"mr", "mrs", "ms", "dr", "st", "vs", "etc", "e.g", "i.e"})


def _is_boundary(text: str, i: int, marks: frozenset) -> bool:
    ch = text[i]
    if ch not in marks:
        return False
    if ch in _NEEDS_SPACE_AFTER:
        if not text[i + 1 : i + 2].isspace():
            return False
        if ch == ".":
            words = text[:i].split()
            if words and words[-1].lower().strip("\"'([") in _ABBREVIATIONS:
                return False
    return True


def count_words(text: str) -> int:
    """Whitespace-separated tokens that contain a letter or digit (a leading emoji is not a word)."""
    return sum(1 for token in text.split() if any(c.isalnum() for c in token))


def next_segment_end(text: str, first: bool, min_clause_words: int = MIN_CLAUSE_WORDS) -> int:
    """Index just past the first complete chunk of `text`, or 0 while none is complete.

    `first` selects first-chunk rules (clause marks allowed once >= min_clause_words
    words precede them); otherwise only sentence ends cut.
    """
    marks = SENTENCE_MARKS | CLAUSE_MARKS if first else SENTENCE_MARKS
    for i in range(len(text)):
        if not _is_boundary(text, i, marks):
            continue
        if text[i] in CLAUSE_MARKS and count_words(text[:i]) < min_clause_words:
            continue
        return i + 1
    return 0
