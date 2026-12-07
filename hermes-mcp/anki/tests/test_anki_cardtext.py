"""Card text for speech: HTML stripping, cloze, media, type-in, length. AI-drafted (Claude Sonnet 5.5); human review pending."""
from __future__ import annotations

import pytest
from anki_testkit import add_note

from stackchan_anki import cardtext as ct
from anki.collection import Collection


@pytest.fixture()
def col(tmp_path):
    c = Collection(str(tmp_path / "c.anki2"))
    yield c
    c.close()


def card_of(col, deck):
    col.decks.select(col.decks.id(deck))
    card = col.sched.getCard()
    assert card is not None
    return card


def test_plain_strips_markup_entities_styles_and_markers():
    html = "<style>.a{}</style>the <b>dog</b> &amp; cat<br>[sound:x.mp3]<div>second</div>[[type:Back]] \\(x^2\\)"
    assert ct.plain(html) == "the dog & cat second x^2"
    assert ct.plain("") == "" and ct.plain(None) == ""


def test_speakable_cuts_at_a_sentence_then_a_word():
    assert ct.speakable("short", 10) == "short"
    text = "One two three. Four five six seven eight nine"
    assert ct.speakable(text, 20) == "One two three. And so on."
    assert ct.speakable("alpha beta gamma delta epsilon", 14) == "alpha beta. And so on."
    assert ct.speakable("word " * 200).endswith("And so on.")
    assert len(ct.speakable("word " * 200)) <= ct.MAX_SPOKEN_CHARS + 12


def test_basic_card_front_and_back(col):
    add_note(col, "Basic", "Spanish", Front="the <b>dog</b> &amp; cat", Back="el perro <i>y</i> el gato")
    t = ct.render_card(card_of(col, "Spanish"))
    assert t.front == "the dog & cat"
    assert t.back == "el perro y el gato"
    assert t.answers == ("el perro y el gato",) and not t.cloze and not t.type_in


def test_cloze_front_is_blank_with_hint_and_back_names_the_answer(col):
    add_note(col, "Cloze", "Bio", Text="The {{c1::mitochondria::organelle}} makes {{c2::ATP}}", Back_Extra="energy")
    t = ct.render_card(card_of(col, "Bio"))
    assert t.front == "The blank, hint organelle makes ATP"
    assert t.cloze == ("mitochondria",) and t.answers == ("mitochondria",)
    assert t.back.startswith("The answer is mitochondria.") and "makes ATP energy" in t.back


def test_cloze_without_hint_and_two_blanks_on_one_card(col):
    add_note(col, "Cloze", "Bio", Text="{{c1::Paris}} is the capital of {{c1::France}}")
    t = ct.render_card(card_of(col, "Bio"))
    assert t.front == "blank is the capital of blank"
    assert t.cloze == ("Paris", "France")
    assert t.back.startswith("The answers are Paris and France.")


def test_images_and_audio_are_not_read_but_announced(col):
    add_note(col, "Basic", "Spanish", Front="What is this? <img src='a.png'> [sound:x.mp3]", Back="a dog")
    t = ct.render_card(card_of(col, "Spanish"))
    assert t.front == f"What is this? {ct.IMAGE_NOTE} {ct.AUDIO_NOTE}"
    assert t.has_image and t.has_audio and t.back == "a dog"


def test_picture_only_card_says_so(col):
    add_note(col, "Basic", "Spanish", Front="<img src='a.png'>", Back="a dog")
    assert ct.render_card(card_of(col, "Spanish")).front == ct.PICTURE_ONLY


def test_type_in_card_expects_the_back_field(col):
    add_note(col, "Basic (type in the answer)", "Typed", Front="Capital of France?", Back="<b>Paris</b>")
    t = ct.render_card(card_of(col, "Typed"))
    assert t.type_in and t.front == "Capital of France?"
    assert t.answers == ("Paris",) and t.back == "The answer is Paris."


def test_type_in_cloze_expects_the_cloze_answers():
    class Card:
        def question(self):
            return '<span class="cloze" data-cloze="Paris" data-ordinal="1">[...]</span> is big [[type:cloze:Text]]'

        def answer(self):
            return "x"

        def note(self):
            raise AssertionError("cloze type-in must not read the field")

    t = ct.render_card(Card())
    assert t.type_in and t.answers == ("Paris",) and t.front == "blank is big"


def test_type_in_with_missing_field_falls_back_to_the_back_text():
    class Card:
        def question(self):
            return "Q [[type:Gone]]"

        def answer(self):
            return "Q <hr id=answer> text"

        def note(self):
            return {}

    t = ct.render_card(Card())
    assert t.type_in and t.answers == ("text",) and t.back == "The answer is text."


def test_empty_back_is_never_silent():
    class Card:
        def question(self):
            return "Q"

        def answer(self):
            return "Q <hr id=answer>"

    assert ct.render_card(Card()).back == "There is no text on the back."
