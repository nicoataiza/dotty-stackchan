"""Card HTML to something a robot can say.

``render_card(card)`` returns a ``CardText``: the front and back as plain sentences (no markup, no
styles, no media), the cloze answers, and the strings an answer may be compared with. Rules:

* ``<style>``/``<script>`` blocks, tags, ``[sound:..]``/``[anki:play:..]`` and ``[[type:..]]`` markers are dropped.
* A cloze on the front is read as "blank" (with its hint); on the back it is "The answer is ...".
* Images and audio are not shown: "This card has an image." / "This card has audio." is added instead.
* Spoken text is limited to ``MAX_SPOKEN_CHARS``, cut at a sentence or word boundary.
* A type-in-the-answer card is flagged (``type_in``); its expected answer is the note field it asks for.
AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import html
import re
from dataclasses import dataclass
from typing import Any

MAX_SPOKEN_CHARS = 400
IMAGE_NOTE = "This card has an image."
AUDIO_NOTE = "This card has audio."
PICTURE_ONLY = "This card is only a picture or a sound, so I can't show it."

_BLOCKS = re.compile(r"<(style|script)\b.*?</\1\s*>", re.S | re.I)
_BREAK = re.compile(r"<\s*/?\s*(br|p|div|li|tr|hr|ul|ol|table)\b[^>]*>", re.I)
_TAGS = re.compile(r"<[^>]*>")
_IMAGE = re.compile(r"<\s*img\b", re.I)
_AUDIO = re.compile(r"\[sound:[^\]]*\]|\[anki:play:[^\]]*\]|<\s*(audio|video)\b", re.I)
_MEDIA_MARK = re.compile(r"\[sound:[^\]]*\]|\[anki:play:[^\]]*\]", re.I)
_TYPE_MARK = re.compile(r"\[\[type:([^\]]*)\]\]")
_ACTIVE_CLOZE = re.compile(r'<span\s+class="cloze"[^>]*?data-cloze="([^"]*)"[^>]*>(.*?)</span>', re.S)
_ANSWER_SPLIT = re.compile(r"<hr\s+id=\"?answer\"?\s*/?>", re.I)
_MATH_DELIMS = re.compile(r"\\[()\[\]]")
_SPACES = re.compile(r"\s+")


@dataclass(frozen=True)
class CardText:
    front: str                      # speakable front (cloze as "blank"), media notes included
    back: str                       # speakable back, media notes excluded, never empty
    answers: tuple[str, ...]        # strings a spoken answer is compared with (cloze answers, field, or the back)
    cloze: tuple[str, ...] = ()     # the cloze answers alone
    type_in: bool = False
    has_image: bool = False
    has_audio: bool = False


def plain(markup: str) -> str:
    """HTML to one line of plain text."""
    text = _BLOCKS.sub(" ", markup or "")
    text = _MEDIA_MARK.sub(" ", text)
    text = _TYPE_MARK.sub(" ", text)
    text = _BREAK.sub(" ", text)
    text = html.unescape(_TAGS.sub("", text))
    return _SPACES.sub(" ", _MATH_DELIMS.sub("", text)).strip()


def speakable(text: str, limit: int = MAX_SPOKEN_CHARS) -> str:
    """Cut ``text`` to ``limit`` characters at a sentence end if there is one past half, else at a word."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)", head)]
    if ends and ends[-1] >= limit // 2:
        return head[: ends[-1]] + " And so on."
    return head.rsplit(" ", 1)[0].rstrip(",;:") + ". And so on."


def _blank(match: re.Match) -> str:
    shown = plain(match.group(2))
    return " blank, hint " + shown.strip("[]") + " " if shown not in ("[...]", "") else " blank "


def _join_notes(text: str, has_image: bool, has_audio: bool) -> str:
    notes = [n for n, on in ((IMAGE_NOTE, has_image), (AUDIO_NOTE, has_audio)) if on]
    return " ".join([text, *notes]) if text else (PICTURE_ONLY if notes else "")


def _split_answer(answer_html: str) -> str:
    """The part of the rendered answer after the divider (the back); the whole answer when there is none."""
    parts = _ANSWER_SPLIT.split(answer_html, maxsplit=1)
    return parts[1] if len(parts) == 2 else answer_html


def _type_field(question_html: str) -> tuple[str, bool] | None:
    """``[[type:Back]]`` -> ("Back", False); ``[[type:cloze:Text]]`` -> ("Text", True)."""
    m = _TYPE_MARK.search(question_html)
    if not m:
        return None
    name = m.group(1)
    return (name[len("cloze:"):], True) if name.startswith("cloze:") else (name, False)


def render_card(card: Any) -> CardText:
    """Build the speech form of a ``Card`` (anything with ``question()``, ``answer()`` and ``note()``)."""
    q_html, a_html = card.question(), card.answer()
    has_image = bool(_IMAGE.search(q_html + a_html))
    has_audio = bool(_AUDIO.search(q_html + a_html))
    cloze = tuple(plain(html.unescape(m.group(1))) for m in _ACTIVE_CLOZE.finditer(q_html))
    front = plain(_ACTIVE_CLOZE.sub(_blank, q_html))
    back = plain(_split_answer(a_html))
    answers = cloze or ((back,) if back else ())
    typed = _type_field(q_html)
    if typed:
        name, is_cloze = typed
        if not (is_cloze and cloze):
            try:
                value = plain(card.note()[name])
            except KeyError:
                value = ""
            answers = (value,) if value else answers
    if cloze or typed:
        who = "answers are" if len(answers) > 1 else "answer is"
        lead = f"The {who} {' and '.join(answers)}." if answers else ""
        back = lead if typed else f"{lead} {plain(a_html)}".strip()
    return CardText(
        front=speakable(_join_notes(front, has_image, has_audio)),
        back=speakable(back or "There is no text on the back."),
        answers=answers, cloze=cloze, type_in=typed is not None, has_image=has_image, has_audio=has_audio)
