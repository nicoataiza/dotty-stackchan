"""HTTP client for the Hermes API server's streaming chat completions.

One public method, ``HermesClient.stream(messages, session_id)``, yields ``Text`` deltas and
``ToolProgress`` events (Hermes's ``event: hermes.tool.progress`` SSE frames) and raises a single
``HermesError`` whose ``kind`` says what went wrong. SSE framing, auth, the conversation header,
timeouts and Hermes's in-stream error frames stay inside this module. Hermes is reached over HTTP
only; nothing from Hermes is imported.

AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import queue
import re
import threading
import time
from dataclasses import dataclass
from typing import Callable, Iterator

import requests
from urllib3.exceptions import TimeoutError as Urllib3Timeout

CONNECT_TIMEOUT_CAP_S = 5.0
SESSION_ID_MAX = 128
_SESSION_ID_BAD = re.compile(r"[^A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class Text:
    """A reply fragment to speak."""

    text: str


@dataclass(frozen=True)
class ToolProgress:
    """A Hermes tool changed state. ``status`` is ``"running"`` or ``"completed"``."""

    tool: str
    status: str
    label: str = ""


class HermesError(Exception):
    """``kind``: ``unreachable`` | ``timeout`` | ``http`` | ``stream`` | ``hermes``.

    The message never contains the API key or the request text.
    """

    def __init__(self, kind: str, detail: str = "") -> None:
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


def session_header_value(prefix: str, session_id: object) -> str:
    """A Hermes-safe conversation id: ``<prefix>-<id>`` with only ``[A-Za-z0-9_.-]``, capped."""
    cleaned = _SESSION_ID_BAD.sub("-", str(session_id)).strip("-")
    return f"{prefix}-{cleaned}"[:SESSION_ID_MAX] if cleaned else prefix


class HermesClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout_s: float,
        *,
        post: Callable[..., requests.Response] = requests.post,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not base_url:
            raise ValueError("HermesClient needs a base_url")
        if timeout_s <= 0:
            raise ValueError("HermesClient timeout_s must be positive")
        base = base_url.rstrip("/")
        self._url = base if base.endswith("/chat/completions") else f"{base}/chat/completions"
        self._api_key = api_key
        self._timeout_s = float(timeout_s)
        self._post = post
        self._clock = clock

    def stream(
        self, messages: list[dict], session_id: str | None = None, **params: object,
    ) -> Iterator[Text | ToolProgress]:
        """Yield the turn as it arrives. The first reply text must arrive within ``timeout_s``
        (tool events do not extend it); after that each read may wait ``timeout_s``."""
        deadline = self._clock() + self._timeout_s
        resp = self._open(messages, session_id, params)
        frames: queue.Queue = queue.Queue()
        # A reader thread feeds a queue so the wait for the next frame can be bounded by the time left,
        # whether or not Hermes sends anything (a blocking socket read cannot be).
        threading.Thread(target=self._pump, args=(resp, frames), daemon=True).start()
        try:
            spoke = False
            while True:
                wait = self._timeout_s if spoke else deadline - self._clock()
                try:
                    kind, value = frames.get(timeout=max(wait, 0)) if wait > 0 else frames.get_nowait()
                except queue.Empty:
                    raise HermesError("timeout", "no reply text within the time limit") from None
                if kind == "end":
                    return
                if kind == "error":
                    raise value
                for item in self._items(*value):
                    spoke = spoke or isinstance(item, Text)
                    yield item
                if not spoke and self._clock() > deadline:
                    raise HermesError("timeout", "no reply text within the time limit")
        finally:
            # close() can wait for the reader thread's blocked read; never make the caller wait with it.
            closer = threading.Thread(target=resp.close, daemon=True)
            closer.start()
            closer.join(0.1)

    def _pump(self, resp, frames: queue.Queue) -> None:
        try:
            for frame in self._frames(resp):
                frames.put(("frame", frame))
            frames.put(("end", None))
        except BaseException as exc:  # noqa: BLE001 - handed to the consumer, which re-raises it
            frames.put(("error", exc))

    def _open(self, messages, session_id, params) -> requests.Response:
        headers = {"Content-Type": "application/json", "Accept": "text/event-stream"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        if session_id:
            headers["X-Hermes-Session-Id"] = session_id
        body = {"model": "hermes-agent", **params, "messages": messages, "stream": True}
        try:
            resp = self._post(
                self._url, json=body, headers=headers, stream=True,
                timeout=(min(CONNECT_TIMEOUT_CAP_S, self._timeout_s), self._timeout_s),
            )
        except requests.exceptions.Timeout as exc:
            raise HermesError("timeout", type(exc).__name__) from None
        except requests.exceptions.RequestException as exc:
            raise HermesError("unreachable", type(exc).__name__) from None
        if resp.status_code != 200:
            resp.close()
            raise HermesError("http", f"status {resp.status_code}")
        return resp

    def _frames(self, resp) -> Iterator[tuple[str | None, dict]]:
        """``(event name, JSON payload)`` per SSE data frame, until ``[DONE]``."""
        event = None
        try:
            for raw in resp.iter_lines(chunk_size=None):
                line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
                if not line:
                    event = None
                elif line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    payload = _json_object(data)
                    if payload is not None:
                        yield event, payload
                else:
                    # ": keepalive" comments carry nothing, but surface a no-op frame so
                    # stream() keeps checking its deadline while Hermes is quiet.
                    yield None, {}
        except requests.exceptions.RequestException as exc:
            # requests reports a read timeout while streaming as a ConnectionError wrapping urllib3's.
            timed_out = isinstance(exc, requests.exceptions.Timeout) or any(
                isinstance(arg, Urllib3Timeout) for arg in exc.args)
            raise HermesError("timeout" if timed_out else "stream", type(exc).__name__) from None

    @staticmethod
    def _items(event: str | None, payload: dict) -> Iterator[Text | ToolProgress]:
        if event == "hermes.tool.progress":
            tool, status = payload.get("tool"), payload.get("status")
            if isinstance(tool, str) and isinstance(status, str):
                label = payload.get("label")
                yield ToolProgress(tool, status, label if isinstance(label, str) else "")
            return
        if event is not None:  # hermes.status, approval.request, ...: not for the speaker
            return
        error = payload.get("error")
        if error:
            message = error.get("message") if isinstance(error, dict) else error
            raise HermesError("hermes", str(message)[:200])
        choices = payload.get("choices")
        for choice in choices if isinstance(choices, list) else []:
            if not isinstance(choice, dict):
                continue
            delta = choice.get("delta")
            content = delta.get("content") if isinstance(delta, dict) else None
            if isinstance(content, str) and content:
                yield Text(content)
            if choice.get("finish_reason") == "error":
                raise HermesError("hermes", "agent failed mid-stream")


def _json_object(data: str) -> dict | None:
    try:
        value = json.loads(data)
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None
