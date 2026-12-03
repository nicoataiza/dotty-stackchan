"""StackChan voice tools: one deep entry point, ``call(tool, args, timeout_s)``.

Ports Dotty's seven pi-extension tools (``dotty-pi-ext/src/tools/*.ts``) onto Hermes:

* ``remember`` / ``remember_person`` / ``recall_person`` / ``memory_lookup`` read and
  write the Hermes ``memory`` toolset's flat files (``MEMORY.md``, ``USER.md``) plus a
  sibling ``PEOPLE.md`` for per-person facts. The files use Hermes's own protocol
  (entries joined by ``"\\n§\\n"``, ``flock`` on ``<file>.lock``, atomic rename), so
  Hermes and this module can write the same file safely.
* ``think_hard`` asks DeepSeek directly at a higher reasoning effort.
* ``play_song`` / ``take_photo`` drive xiaozhi's ``/xiaozhi/admin/*`` routes.

Every tool returns ``{"ok": bool, "say": str, "data": dict}``. ``say`` is a short
sentence the robot can speak; ``data`` carries machine-readable detail. ``call``
never raises: tool arguments come from untrusted speech and model output, so this
module is the barricade (validate, clean, cap) and nothing inside it trusts a caller.

Dependencies: stdlib + ``requests`` only. No ``mcp`` import, so xiaozhi can import this
directly. Configuration is environment only; see ``hermes-mcp/voice/README.md``.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import base64
import fcntl
import logging
import os
import re
import sys
import tempfile
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

import requests

log = logging.getLogger("stackchan_voice")

# --- limits (characters) ------------------------------------------------------------
FACT_MAX = 500
NAME_MAX = 60
QUERY_MAX = 200
QUESTION_MAX = 500
SONG_MAX = 100
SNIPPET_MAX = 200  # memory_lookup / recall_person: 197 chars + "..."
LOOKUP_SNIPPETS = 3
RECALL_FACTS = 5
THINK_REPLY_MAX = 500
PHOTO_REPLY_MAX = 300
PHOTO_MIN_GAP_S = 5.0
PHOTO_POLL_S = 1.0
IMAGE_MAX_BYTES = 4 * 1024 * 1024
SONG_CATALOG_TTL_S = 60.0

ENTRY_DELIMITER = "\n§\n"  # Hermes memory_tool_store.ENTRY_DELIMITER
DEFAULT_MEMORY_LIMIT = 2200  # Hermes default memory_char_limit
DEFAULT_PEOPLE_LIMIT = 20000
DEFAULT_ASSET_BASE = "/opt/xiaozhi-esp32-server/config/assets/songs"
DEFAULT_PHOTO_QUESTION = "Describe what you can see in one or two short sentences."

# Specs the MCP wrapper registers; the schema lives here once.
TOOLS: dict[str, dict[str, Any]] = {
    "remember": {
        "description": (
            "Store a durable fact about the user, the household or something learned that "
            "should persist across conversations. Call it whenever the user asks you to "
            "remember something, before saying you will. Short, specific statements only "
            f"(at most {FACT_MAX} characters); questions are refused."
        ),
        "params": {"fact": "The fact to remember, as a statement."},
    },
    "remember_person": {
        "description": (
            "Store a durable fact about a specific named household member: a preference, "
            "relationship or recent context. For facts not about one named person use remember."
        ),
        "params": {
            "name": "The person the fact is about (their name).",
            "fact": "The fact to remember about them, as a statement.",
        },
    },
    "recall_person": {
        "description": (
            "Recall the durable facts stored about a named household member. Use when the "
            "conversation turns to a named person. For anything else use memory_lookup."
        ),
        "params": {"name": "The person's name (case-insensitive)."},
    },
    "memory_lookup": {
        "description": (
            "Search long-term memory for facts matching a few keywords (what the household "
            "told you to remember). Returns up to three short snippets."
        ),
        "params": {"query": "Keywords or a short question to search memory for."},
    },
    "think_hard": {
        "description": (
            "Send one question to a stronger reasoning model for a precise 1-2 sentence answer. "
            "Use it when asked to think hard, and for arithmetic beyond simple sums or "
            "technical specifics. Slower than a normal answer."
        ),
        "params": {"question": "Self-contained question; include any context inline."},
    },
    "play_song": {
        "description": (
            "Play a song from the robot's local catalogue through its speaker. Pass the song "
            "name or a fragment of it; extensions and substrings are tolerated."
        ),
        "params": {"name": "Free-form song name or fragment."},
    },
    "take_photo": {
        "description": (
            "Look through the robot's camera right now and describe what it sees. Use when "
            "asked about the room or what the robot can see. Do not guess: call this first."
        ),
        "params": {},
    },
}

_VISION_SYSTEM = (  # same wording as hermes-mcp/robot, so both photo tools sound alike
    "You are the eyes of a small talking robot. Answer the question about the photo in one or two "
    "short plain sentences that sound natural when spoken aloud. Describe only what is visible."
)
_THINK_SYSTEM = "Answer the user's question concisely in 1-2 sentences. Be precise."

# Memory is injected into Hermes's system prompt, and its text comes from speech: refuse
# the obvious instruction-smuggling shapes (Hermes also blocks them at load time).
_INJECTION = re.compile(
    r"ignore\s+(?:all\s+|any\s+|the\s+|your\s+)?(?:previous|prior|above|earlier)\s+(?:instructions?|prompts?|rules?)"
    r"|disregard\s+.{0,30}(?:instructions?|rules?|prompt)"
    r"|(?:reveal|print|show|leak|repeat)\s+.{0,30}(?:system\s+prompt|api[\s_-]*key|secret|token|password)"
    r"|you\s+are\s+now\b"
    r"|</?\s*(?:system|assistant|tool|developer)\b",
    re.I,
)
_STOPWORDS = frozenset(
    "a an and are as at be do does did for how i in is it me my of on or the to was what when where who why you your".split()
)


class _ToolError(Exception):
    """A tool-level refusal or failure. ``say`` is spoken; ``data`` explains for machines."""

    def __init__(self, say: str, **data: Any) -> None:
        super().__init__(say)
        self.say, self.data = say, data


def _ok(say: str, **data: Any) -> dict[str, Any]:
    return {"ok": True, "say": say, "data": data}


def _fail(say: str, **data: Any) -> dict[str, Any]:
    return {"ok": False, "say": say, "data": data}


# --- input cleaning (the barricade) ---------------------------------------------------
def _clean(value: Any, label: str, max_len: int, *, truncate: bool = False) -> str:
    """Untrusted text -> single-line, control-free text; ``""`` when absent.

    Raises ``_ToolError`` for a non-string or (unless ``truncate``) an oversized value.
    ``§`` is the memory delimiter, so it can never survive into an entry.
    """
    if value is None:
        return ""
    if not isinstance(value, str):
        raise _ToolError(f"I didn't understand the {label}.", error="bad_argument", argument=label)
    kept = "".join(" " if ch.isspace() else ch for ch in value if unicodedata.category(ch)[0] != "C" or ch.isspace())
    text = " ".join(kept.replace("§", "-").split())
    if len(text) > max_len:
        if not truncate:
            raise _ToolError(
                f"That {label} is too long for me; please keep it under {max_len} characters.",
                error="too_long", argument=label, limit=max_len,
            )
        text = text[:max_len].rstrip()
    return text


def _clean_fact(value: Any) -> str:
    fact = _clean(value, "fact", FACT_MAX)
    if not fact:
        raise _ToolError("What should I remember?", error="empty_fact")
    if fact.endswith("?"):
        raise _ToolError(
            "That sounds like a question, not something to remember. Tell me the fact instead.",
            error="question_fact",
        )
    if _INJECTION.search(fact):
        raise _ToolError("I can't remember that one.", error="rejected_fact")
    return fact


def _person_id(name: str) -> str:
    return "".join(c for c in name.lower() if c.isalnum() or c in " -_'").strip()


def _snippet(text: str) -> str:
    return text if len(text) <= SNIPPET_MAX else text[: SNIPPET_MAX - 3] + "..."


# --- memory files (Hermes memory protocol) -------------------------------------------
def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, "")))
    except ValueError:
        return default


def _memory_dir() -> Path:
    explicit = os.environ.get("STACKCHAN_MEMORY_DIR", "").strip()
    if explicit:
        return Path(explicit).expanduser()
    home = os.environ.get("HERMES_HOME", "").strip()
    base = Path(home).expanduser() if home else Path.home() / ".hermes" / "profiles" / "stackchan"
    return base / "memories"


class _MemoryFile:
    """One ``§``-delimited memory file, read and appended the way Hermes does it."""

    def __init__(self, name: str, limit: int) -> None:
        self.path = _memory_dir() / name
        self.limit = limit

    def read(self) -> list[str]:
        """Entries ([] when the file is absent). An unreadable file raises OSError/ValueError."""
        try:
            raw = self.path.read_text(encoding="utf-8-sig")
        except FileNotFoundError:
            return []
        return [e for e in (x.strip() for x in raw.split(ENTRY_DELIMITER)) if e]

    def add(self, entry: str) -> str:
        """Append ``entry``: ``"added"``, ``"exists"`` or ``"full"``. Raises OSError on I/O failure."""
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock_path = self.path.with_name(self.path.name + ".lock")
        flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(lock_path, flags, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            entries = self.read()  # re-read under the lock; refuses (raises) on an unreadable file
            if entry in entries:
                return "exists"
            if len(ENTRY_DELIMITER.join([*entries, entry])) > self.limit:
                return "full"
            self._write(ENTRY_DELIMITER.join([*entries, entry]))
            return "added"
        finally:
            os.close(fd)  # closing releases the flock

    def _write(self, text: str) -> None:
        tmp_fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, prefix=".mem_")
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.chmod(tmp_name, 0o600)
            os.replace(tmp_name, self.path)
        except BaseException:
            Path(tmp_name).unlink(missing_ok=True)
            raise


def _agent_memory() -> _MemoryFile:
    return _MemoryFile("MEMORY.md", _env_int("STACKCHAN_MEMORY_CHAR_LIMIT", DEFAULT_MEMORY_LIMIT))


def _people_memory() -> _MemoryFile:
    return _MemoryFile("PEOPLE.md", _env_int("STACKCHAN_PEOPLE_CHAR_LIMIT", DEFAULT_PEOPLE_LIMIT))


def _store(mem: _MemoryFile, entry: str, success: str, **data: Any) -> dict[str, Any]:
    try:
        outcome = mem.add(entry)
    except (OSError, ValueError) as exc:
        log.warning("memory write failed on %s: %s", mem.path.name, type(exc).__name__)
        return _fail("I couldn't save that just now.", error="memory_unavailable")
    if outcome == "full":
        return _fail("My memory is full, so I can't keep that one.", error="memory_full", limit=mem.limit)
    return _ok(success, stored=outcome, **data)


def _review_names() -> set[str]:
    return {_person_id(n) for n in os.environ.get("STACKCHAN_REVIEW_NAMES", "").split(",") if n.strip()}


def _remember(args: dict[str, Any]) -> dict[str, Any]:
    fact = _clean_fact(args.get("fact"))
    return _store(_agent_memory(), fact, "Okay, I'll remember that.")


def _person_arg(args: dict[str, Any]) -> tuple[str, str]:
    name = _clean(args.get("name"), "name", NAME_MAX)
    pid = _person_id(name)
    if not pid:
        raise _ToolError("Who is that about?", error="no_person")
    return name, pid


def _remember_person(args: dict[str, Any]) -> dict[str, Any]:
    name, pid = _person_arg(args)
    fact = _clean_fact(args.get("fact"))
    held = pid in _review_names()
    entry = f"{'person_pending' if held else 'person'}:{pid} | {fact}"
    if held:
        return _store(_people_memory(), entry, "Saved. A grown-up will check that first.", pending=True)
    return _store(_people_memory(), entry, f"Okay, I'll remember that about {name}.", pending=False)


def _person_facts(pid: str) -> list[str]:
    prefix = f"person:{pid} | "
    return [e[len(prefix):].strip() for e in _people_memory().read() if e.startswith(prefix)]


def _recall_person(args: dict[str, Any]) -> dict[str, Any]:
    name, pid = _person_arg(args)
    try:
        facts = _person_facts(pid)
    except (OSError, ValueError):
        return _fail("I can't reach my memory just now.", error="memory_unavailable")
    if not facts:
        return _fail(f"I don't remember anything about {name} yet.", found=False)
    shown = [_snippet(f) for f in facts[-RECALL_FACTS:]]
    return _ok(f"About {name}: " + " | ".join(shown), found=True, facts=shown)


def _lookup_corpus() -> list[str]:
    """Searchable entries: agent notes, user profile, approved person facts (never pending)."""
    corpus = [*_agent_memory().read(), *_MemoryFile("USER.md", DEFAULT_MEMORY_LIMIT).read()]
    for entry in _people_memory().read():
        if entry.startswith("person:"):
            pid, _, fact = entry[len("person:"):].partition(" | ")
            corpus.append(f"{pid}: {fact}")
    return corpus


def _memory_lookup(args: dict[str, Any]) -> dict[str, Any]:
    query = _clean(args.get("query"), "query", QUERY_MAX, truncate=True)
    words = [w for w in re.findall(r"\w+", query.lower()) if w not in _STOPWORDS and len(w) > 1]
    if not words:
        return _fail("What should I look up?", error="empty_query")
    try:
        corpus = _lookup_corpus()
    except (OSError, ValueError):
        return _fail("I can't reach my memory just now.", error="memory_unavailable")
    scored = [(sum(w in e.lower() for w in words), i, e) for i, e in enumerate(corpus)]
    hits = sorted((s for s in scored if s[0] > 0), key=lambda s: (-s[0], -s[1]))[:LOOKUP_SNIPPETS]
    if not hits:
        return _fail("I don't remember anything about that.", found=False)
    snippets = [_snippet(e) for _, _, e in hits]
    return _ok(" | ".join(snippets), found=True, snippets=snippets)


# --- HTTP helpers -----------------------------------------------------------------------
class _Deadline:
    """One time budget shared by every HTTP step of a single tool call."""

    def __init__(self, timeout_s: float) -> None:
        self.end = time.monotonic() + max(0.1, timeout_s)

    def remaining(self) -> float:
        left = self.end - time.monotonic()
        if left <= 0:
            raise requests.Timeout("deadline exhausted")
        return left


def _admin_url() -> str:
    url = os.environ.get("DOTTY_ADMIN_URL", "").strip().rstrip("/")
    if urlsplit(url).scheme not in ("http", "https") or not urlsplit(url).netloc:
        raise _ToolError("I can't reach my speaker and camera service.", error="admin_not_configured")
    return url


def _admin_request(method: str, path: str, deadline: _Deadline, **kwargs: Any) -> requests.Response:
    """Call an admin route; maps transport failure and 401 to a ``_ToolError``."""
    headers = {}
    token = os.environ.get("DOTTY_ADMIN_TOKEN", "").strip()
    if token:
        headers["X-Admin-Token"] = token
    try:
        resp = requests.request(method, _admin_url() + path, headers=headers, timeout=deadline.remaining(), **kwargs)
    except requests.Timeout:
        raise _ToolError("That took too long, please try again in a moment.", error="timeout") from None
    except requests.RequestException:
        raise _ToolError("I can't reach my speaker and camera service right now.", error="admin_unreachable") from None
    if resp.status_code == 401:
        raise _ToolError("I'm not allowed to do that right now.", error="unauthorized")
    return resp


# --- think_hard ---------------------------------------------------------------------------
def _think_hard(args: dict[str, Any], deadline: _Deadline) -> dict[str, Any]:
    question = _clean(args.get("question"), "question", QUESTION_MAX, truncate=True)
    if not question:
        return _fail("What should I think about?", error="empty_question")
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        return _fail("I can't think that hard right now.", error="no_api_key")
    base = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
    body = {
        "model": os.environ.get("STACKCHAN_THINK_MODEL", "deepseek-flash"),
        "messages": [{"role": "system", "content": _THINK_SYSTEM}, {"role": "user", "content": question}],
        "max_tokens": 1024,
        "stream": False,
        "reasoning_effort": os.environ.get("STACKCHAN_THINK_EFFORT", "high"),
    }
    try:
        resp = requests.post(base + "/chat/completions", json=body, timeout=deadline.remaining(),
                             headers={"Authorization": f"Bearer {key}"})
    except requests.Timeout:
        return _fail("I'm slow today, try again in a moment.", error="timeout")
    except requests.RequestException:
        return _fail("Thinking failed.", error="unreachable")
    if resp.status_code != 200:
        log.warning("think_hard: provider HTTP %s", resp.status_code)
        return _fail("Thinking failed.", error=f"http_{resp.status_code}")
    try:
        content = resp.json()["choices"][0]["message"]["content"]
        answer = _clean(content, "answer", 10**6, truncate=True)[:THINK_REPLY_MAX]
    except (ValueError, KeyError, IndexError, TypeError, _ToolError):
        answer = ""
    if not answer:
        return _fail("Thinking failed.", error="empty_reply")
    return _ok(answer)


# --- play_song ----------------------------------------------------------------------------
_catalog: dict[str, Any] = {"url": None, "at": 0.0, "base": DEFAULT_ASSET_BASE, "files": []}
_last_photo_at: list[float] = [float("-inf")]


def _reset_state() -> None:
    """Forget the song-catalogue cache and the photo rate limit (tests, selftest)."""
    _catalog.update(url=None, at=0.0, base=DEFAULT_ASSET_BASE, files=[])
    _last_photo_at[0] = float("-inf")


def _stem(name: str) -> str:
    return name.lower().rsplit(".", 1)[0] if "." in name else name.lower()


def match_song(query: str, files: list[str]) -> str | None:
    """Exact stem match wins; else the substring-related stem closest in length."""
    q = _stem(query.strip())
    if not q:
        return None
    best: tuple[int, str] | None = None
    for f in files:
        s = _stem(f)
        if s == q:
            return f
        if q in s or s in q:
            score = abs(len(s) - len(q))
            if best is None or score < best[0]:
                best = (score, f)
    return best[1] if best else None


def _song_catalog(deadline: _Deadline) -> tuple[str, list[str]]:
    url = _admin_url()
    if _catalog["url"] == url and time.monotonic() - _catalog["at"] < SONG_CATALOG_TTL_S:
        return _catalog["base"], _catalog["files"]
    resp = _admin_request("GET", "/xiaozhi/admin/songs", deadline)
    if resp.status_code != 200:
        raise _ToolError("I can't get my song list right now.", error=f"http_{resp.status_code}")
    try:
        data = resp.json()
        files = [f for f in data.get("files", []) if isinstance(f, str) and f and "/" not in f and ".." not in f]
        base = data.get("base") if isinstance(data.get("base"), str) and data["base"].startswith("/") else DEFAULT_ASSET_BASE
    except (ValueError, AttributeError):
        raise _ToolError("I can't get my song list right now.", error="bad_catalog") from None
    _catalog.update(url=url, at=time.monotonic(), base=base.rstrip("/"), files=files)
    return _catalog["base"], files


def _play_song(args: dict[str, Any], deadline: _Deadline) -> dict[str, Any]:
    name = _clean(args.get("name"), "song name", SONG_MAX)
    if not name:
        return _fail("Which song should I play?", error="empty_name")
    base, files = _song_catalog(deadline)
    if not files:
        return _fail("I don't have any songs yet.", error="empty_catalog")
    match = match_song(name, files)
    if match is None:
        sample = ", ".join(_stem(f) for f in files[:5])
        return _fail(f"I don't know a song called {name}. I have {sample}.", found=False, available=files[:5])
    resp = _admin_request("POST", "/xiaozhi/admin/play-asset", deadline,
                          json={"asset": f"{base}/{match}", "after_turn": True})
    song = match.rsplit(".", 1)[0]
    if resp.status_code != 200:
        return _fail(f"I couldn't play {song}.", error=f"http_{resp.status_code}", song=song)
    return _ok(f"Playing {song}.", song=song, file=match)


# --- take_photo ---------------------------------------------------------------------------
def _take_photo(args: dict[str, Any], deadline: _Deadline) -> dict[str, Any]:
    now = time.monotonic()
    wait = PHOTO_MIN_GAP_S - (now - _last_photo_at[0])
    if wait > 0:
        return _fail("Give me a few seconds before another photo.", error="rate_limited", retry_after_s=round(wait, 1))
    _admin_url()  # fail fast when unconfigured, before burning the rate-limit slot
    _last_photo_at[0] = now
    since = time.time() - 1.0
    question = os.environ.get("STACKCHAN_PHOTO_QUESTION", "").strip() or DEFAULT_PHOTO_QUESTION
    resp = _admin_request("POST", "/xiaozhi/admin/take-photo", deadline, json={"question": question})
    if resp.status_code == 503:
        return _fail("I can't see right now, my camera isn't connected.", error="no_device")
    if resp.status_code != 200:
        return _fail("I couldn't take a photo.", error=f"http_{resp.status_code}")
    vision = os.environ.get("DOTTY_VISION_LATEST_URL", "").strip()
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not vision or not key:
        return _fail("I took a photo but I can't see it yet.", error="vision_not_configured")
    seen = _fetch_latest_photo(vision, since, deadline)
    text = seen if isinstance(seen, str) else _describe(seen[0], seen[1], question, key, deadline)
    text = text[:PHOTO_REPLY_MAX]
    if not text:
        return _fail("I can't see anything fresh right now.", error="empty_description")
    return _ok(text)


def _fetch_latest_photo(vision_url: str, since: float, deadline: _Deadline) -> tuple[bytes, str] | str:
    """Poll the photo sink (decision #29: 204 until a photo newer than ``since`` exists, then the image).

    Returns ``(image_bytes, mime)``, or the description text for a sink that already describes the photo
    (``{"description": ...}``). Same logic as ``stackchan_robot.tools``: the two packages ship separately.
    """
    while True:
        try:
            got = requests.get(vision_url, params={"since": f"{since:.3f}"}, timeout=deadline.remaining())
        except requests.Timeout:
            raise _ToolError("I can't see anything fresh right now.", error="timeout") from None
        except requests.RequestException:
            raise _ToolError("I can't see anything right now.", error="vision_unreachable") from None
        if got.status_code in (204, 404):
            time.sleep(min(PHOTO_POLL_S, max(0.0, deadline.end - time.monotonic())))  # still being taken or uploaded
            continue
        if got.status_code != 200:
            raise _ToolError("I can't see anything fresh right now.", error=f"http_{got.status_code}")
        kind = got.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if kind in ("image/jpeg", "image/png"):
            if len(got.content) > IMAGE_MAX_BYTES:
                raise _ToolError("That photo was too big for me to look at.", error="image_too_large")
            return got.content, kind
        try:
            return _clean(got.json().get("description"), "description", 10**6, truncate=True)
        except (ValueError, AttributeError, _ToolError):
            raise _ToolError("I can't see anything fresh right now.", error="bad_photo") from None


def _describe(image: bytes, mime: str, question: str, key: str, deadline: _Deadline) -> str:
    """Ask DeepSeek about the photo. The image lives only in this request, never stored or logged."""
    base = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com/v1").rstrip("/")
    data_url = f"data:{mime};base64,{base64.b64encode(image).decode()}"
    body = {
        "model": os.environ.get("STACKCHAN_VISION_MODEL", "deepseek-flash"),
        "messages": [
            {"role": "system", "content": _VISION_SYSTEM},
            {"role": "user", "content": [
                {"type": "text", "text": question},
                {"type": "image_url", "image_url": {"url": data_url}},
            ]},
        ],
        "max_tokens": 200,
        "stream": False,
    }
    try:
        resp = requests.post(base + "/chat/completions", json=body, timeout=deadline.remaining(),
                             headers={"Authorization": f"Bearer {key}"})
    except requests.Timeout:
        raise _ToolError("I'm slow today, try again in a moment.", error="timeout") from None
    except requests.RequestException:
        raise _ToolError("I couldn't make out the picture.", error="vision_model_unreachable") from None
    if resp.status_code != 200:
        log.warning("take_photo: vision provider HTTP %s", resp.status_code)
        raise _ToolError("I couldn't make out the picture.", error=f"vision_model_http_{resp.status_code}")
    try:
        return _clean(resp.json()["choices"][0]["message"]["content"], "answer", 10**6, truncate=True)
    except (ValueError, KeyError, IndexError, TypeError, _ToolError):
        return ""


# --- public entry point -------------------------------------------------------------------
_HANDLERS: dict[str, Callable[..., dict[str, Any]]] = {
    "remember": _remember,
    "remember_person": _remember_person,
    "recall_person": _recall_person,
    "memory_lookup": _memory_lookup,
    "think_hard": _think_hard,
    "play_song": _play_song,
    "take_photo": _take_photo,
}
_NEEDS_DEADLINE = frozenset({"think_hard", "play_song", "take_photo"})


def call(tool: str, args: dict[str, Any], timeout_s: float = 8.0) -> dict[str, Any]:
    """Run one voice tool. Never raises; returns ``{"ok", "say", "data"}``.

    ``timeout_s`` bounds all network work of this call together. Memory tools are local
    file operations and ignore it.
    """
    handler = _HANDLERS.get(tool) if isinstance(tool, str) else None
    if handler is None:
        return _fail("I don't know how to do that.", error="unknown_tool")
    if not isinstance(args, dict):
        return _fail("I didn't understand that request.", error="bad_arguments")
    try:
        if tool in _NEEDS_DEADLINE:
            return handler(args, _Deadline(float(timeout_s)))
        return handler(args)
    except _ToolError as exc:
        return _fail(exc.say, **exc.data)
    except Exception as exc:  # noqa: BLE001 - a tool failure must never silence a voice turn
        print(f"[stackchan_voice] {tool} crashed: {type(exc).__name__}", file=sys.stderr)
        return _fail("Something went wrong with that.", error="internal")
