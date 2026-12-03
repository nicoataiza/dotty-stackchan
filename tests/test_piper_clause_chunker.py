"""custom-providers/piper_local/clause_chunker.py: first chunk ends at the first clause mark once
>= 3 words precede it (DW-2.4); otherwise sentence chunking. Later chunks are per sentence."""
import importlib.util
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parent.parent / "custom-providers" / "piper_local" / "clause_chunker.py"
spec = importlib.util.spec_from_file_location("clause_chunker", SRC)
cc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cc)


def first(text):
    end = cc.next_segment_end(text, first=True)
    return text[:end]


def later(text):
    end = cc.next_segment_end(text, first=False)
    return text[:end]


# ---- DW-2.4: first chunk at the first clause with >= 3 words -----------------------

def test_DW_2_4_first_chunk_ends_at_comma_with_three_words():
    assert first("Well I think, that is fine. Next") == "Well I think,"


@pytest.mark.parametrize("mark", [",", ";", ":", "—", "，", "、", "；", "："])
def test_DW_2_4_every_clause_mark_cuts(mark):
    text = f"one two three{mark} four five"
    assert first(text) == f"one two three{mark}"


def test_DW_2_4_clause_with_fewer_than_three_words_is_skipped():
    # "Hi there," is 2 words: not a chunk; the next clause (5 words) is.
    assert first("Hi there, how are you doing, friend?") == "Hi there, how are you doing,"


def test_DW_2_4_falls_back_to_sentence_when_no_clause_qualifies():
    assert first("Hi there, friend. More text") == "Hi there, friend."


def test_DW_2_4_short_sentence_is_a_chunk_even_under_three_words():
    assert first("Sure! Here is a longer one") == "Sure!"


def test_DW_2_4_no_boundary_yet_returns_zero():
    assert cc.next_segment_end("one two three four", first=True) == 0
    assert cc.next_segment_end("", first=True) == 0


def test_DW_2_4_exactly_three_words_qualifies_two_does_not():
    assert first("a b c, d") == "a b c,"
    assert first("a b, c d e, f") == "a b, c d e,"


def test_leading_emoji_does_not_count_as_a_word():
    assert first("😊 Sure thing, friend, ok") == "😊 Sure thing, friend,"


# ---- later chunks: per sentence --------------------------------------------------

def test_later_chunks_ignore_clause_marks():
    assert later("one two three, four five. Six") == "one two three, four five."


def test_later_chunk_incomplete_sentence_waits():
    assert later("one two three, four five") == ""


@pytest.mark.parametrize("mark", list(".!?…。！？"))
def test_sentence_marks_end_a_later_chunk(mark):
    text = f"Hello world{mark} Next"
    assert later(text).startswith("Hello world" + mark)


# ---- streaming safety: numbers, abbreviations, trailing marks -----------------------

def test_decimal_point_is_not_a_boundary():
    assert later("It costs 3.5 dollars. Next") == "It costs 3.5 dollars."


def test_thousands_separator_and_clock_are_not_clause_marks():
    assert first("It is 1,000 or 12:30 today, ok") == "It is 1,000 or 12:30 today,"


def test_trailing_ascii_mark_waits_for_following_whitespace():
    # Streamed buffer ends in "." : could be "3." + "5", so it is held until the next token.
    assert cc.next_segment_end("It costs 3.", first=False) == 0
    assert cc.next_segment_end("one two three,", first=True) == 0
    assert cc.next_segment_end("one two three, ", first=True) == len("one two three,")


@pytest.mark.parametrize("abbr", ["Mr", "Mrs", "Dr", "vs", "e.g", "etc"])
def test_abbreviation_period_is_not_a_boundary(abbr):
    assert later(f"I asked {abbr}. Smith about it. Done") == f"I asked {abbr}. Smith about it."


def test_count_words_ignores_punctuation_only_tokens():
    assert cc.count_words("😊 — hello  world !!") == 2
    assert cc.count_words("") == 0


def test_min_clause_words_is_configurable():
    assert cc.next_segment_end("a b, c", first=True, min_clause_words=2) == len("a b,")
    assert cc.next_segment_end("a b, c", first=True, min_clause_words=5) == 0
