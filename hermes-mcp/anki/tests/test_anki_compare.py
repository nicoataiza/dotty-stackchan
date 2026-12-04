"""The comparison aid. AI-drafted (Claude Sonnet 5.5); human review pending."""
from __future__ import annotations

import pytest

from stackchan_anki.compare import compare, normalize, variants


def test_normalize_folds_case_punctuation_and_latin_accents_only():
    assert normalize("  El  Perro, ¡Está! ") == "el perro esta"
    assert normalize("São Paulo") == "sao paulo"
    assert normalize("日本語、です。") == "日本語 です"
    assert normalize("हिंदी") == "हिंदी"  # non-Latin marks are kept
    assert normalize(None) == ""


def test_variants_split_parentheses_and_alternatives_without_duplicates():
    v = variants(["el perro (the dog) / el can; perro"])
    assert {"el perro", "el can", "perro"} <= set(v) and "the dog" not in v
    assert variants(["", "  "]) == []
    assert len(variants([f"a{i}" for i in range(20)])) == 8


@pytest.mark.parametrize("given,expected,hint", [
    ("Paris", ["Paris"], "exact"),
    ("paris!", ["Paris"], "exact"),
    ("it is Paris I think", ["Paris"], "close"),
    ("the dog", ["dog the"], "close"),
    ("mitochondrion", ["mitochondria"], "close"),
    ("the powerhouse", ["the powerhouse of the cell"], "partial"),
    ("banana", ["Paris"], "different"),
    ("", ["Paris"], "none"),
    ("   ", ["Paris"], "none"),
    ("anything", [], "unknown"),
    ("perro", ["el perro (the dog)"], "partial"),
])
def test_hint(given, expected, hint):
    assert compare(given, expected)["hint"] == hint


def test_facts_returned_for_the_model():
    r = compare("the powerhouse", ["the powerhouse of the cell"])
    assert r["given"] == "the powerhouse" and r["missing_words"] == ["of", "cell"]
    assert 0.5 <= r["similarity"] < 1 and not r["exact"] and not r["contains_expected"]
    r = compare("Paris", ["Paris"])
    assert r["exact"] and r["similarity"] == 1.0 and r["missing_words"] == []
    assert compare("x" * 500, ["y"])["given"] == "x" * 200
