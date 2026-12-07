"""HermesClient against a real loopback HTTP server that speaks Hermes's SSE dialect.

Covers DW-5.3 (refused / timeout / HTTP 500 are reported as typed errors, within the limit) and the
tool-progress frames Phase 7 relies on. AI-drafted (Claude Sonnet 5.5); human review pending.
"""
from __future__ import annotations

import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from hermes_voice.hermes_client import (  # noqa: E402
    HermesClient, HermesError, Text, ToolProgress, session_header_value,
)


def chunk(content=None, finish=None, **extra):
    delta = {} if content is None else {"content": content}
    return "data: " + json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **extra}) + "\n\n"


def tool_frame(tool, status, label=""):
    body = {"tool": tool, "toolCallId": "c1", "status": status}
    if label:
        body["label"] = label
    return "event: hermes.tool.progress\ndata: " + json.dumps(body) + "\n\n"


class FakeHermes:
    """Serves one scripted reply per request: (status, [frame or float delay seconds])."""

    def __init__(self, status=200, script=()):
        self.status, self.script = status, list(script)
        self.requests: list[dict] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                length = int(self.headers.get("Content-Length", 0))
                outer.requests.append({"path": self.path, "headers": dict(self.headers),
                                       "body": json.loads(self.rfile.read(length))})
                self.send_response(outer.status)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                try:
                    for item in outer.script:
                        if isinstance(item, (int, float)):
                            time.sleep(item)
                            continue
                        data = item.encode()
                        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                        self.wfile.flush()
                    self.wfile.write(b"0\r\n\r\n")
                except OSError:
                    pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def hermes():
    made = []

    def make(**kw):
        made.append(FakeHermes(**kw))
        return made[-1]

    yield make
    for h in made:
        h.close()


def collect(client, **kw):
    return list(client.stream([{"role": "user", "content": "hi"}], **kw))


def test_streams_text_and_tool_progress_in_order(hermes):
    h = hermes(script=[
        ": keepalive\n\n",
        tool_frame("tool_describe", "running", "Reading tool details"),
        tool_frame("tool_describe", "completed"),
        "event: hermes.status\ndata: {\"status\": \"thinking\"}\n\n",
        chunk(None, role="assistant"),
        chunk("\n\n\U0001F60A"), chunk("Hello"), chunk(" there."),
        chunk(None, "stop"), "data: [DONE]\n\n",
    ])
    got = collect(HermesClient(h.url, "sekrit", 5), session_id="stackchan-abc", max_tokens=99)
    assert got == [
        ToolProgress("tool_describe", "running", "Reading tool details"),
        ToolProgress("tool_describe", "completed", ""),
        Text("\n\n\U0001F60A"), Text("Hello"), Text(" there."),
    ]
    req = h.requests[0]
    assert req["path"] == "/v1/chat/completions"
    assert req["headers"]["Authorization"] == "Bearer sekrit"
    assert req["headers"]["X-Hermes-Session-Id"] == "stackchan-abc"
    assert req["body"]["stream"] is True and req["body"]["max_tokens"] == 99
    assert req["body"]["messages"] == [{"role": "user", "content": "hi"}]


def test_no_key_no_session_sends_neither_header(hermes):
    h = hermes(script=[chunk("ok"), "data: [DONE]\n\n"])
    collect(HermesClient(h.url + "/chat/completions", "", 5))
    assert "Authorization" not in h.requests[0]["headers"]
    assert "X-Hermes-Session-Id" not in h.requests[0]["headers"]


def test_garbage_frames_are_skipped(hermes):
    h = hermes(script=[
        "data: not json\n\n", "data: [1, 2]\n\n", "event: hermes.tool.progress\ndata: {\"tool\": 5}\n\n",
        "data: {\"choices\": \"nope\"}\n\n", "data: {\"choices\": [3, {\"delta\": \"x\"}]}\n\n",
        "id: 7\n\n", chunk(""), chunk("fine"), "data: [DONE]\n\n",
    ])
    assert collect(HermesClient(h.url, "k", 5)) == [Text("fine")]


def test_connection_refused_is_unreachable():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(HermesError) as err:
        collect(HermesClient(f"http://127.0.0.1:{port}/v1", "k", 2))
    assert err.value.kind == "unreachable"


@pytest.mark.parametrize("status", [401, 500, 503])
def test_http_errors_carry_the_status_but_never_the_key(hermes, status):
    h = hermes(status=status, script=["{}"])
    with pytest.raises(HermesError) as err:
        collect(HermesClient(h.url, "sekrit-key", 5))
    assert err.value.kind == "http" and str(status) in str(err.value)
    assert "sekrit" not in str(err.value)


def test_a_silent_server_times_out_within_the_limit(hermes):
    h = hermes(script=[2.0, chunk("late")])
    started = time.monotonic()
    with pytest.raises(HermesError) as err:
        collect(HermesClient(h.url, "k", 0.4))
    assert err.value.kind == "timeout"
    assert time.monotonic() - started < 1.5


def test_a_tool_frame_just_before_the_deadline_then_silence_still_times_out_on_time(hermes):
    h = hermes(script=[0.6, tool_frame("mcp__voice__memory_lookup", "running"), 5.0, chunk("late")])
    started = time.monotonic()
    with pytest.raises(HermesError) as err:
        collect(HermesClient(h.url, "k", 1.0))
    elapsed = time.monotonic() - started
    assert err.value.kind == "timeout" and elapsed < 1.0 + 0.4      # not ~2x timeout_s


def test_connect_timeout_is_reported_as_timeout():
    import requests

    def post(*a, **k):
        raise requests.exceptions.ConnectTimeout()

    with pytest.raises(HermesError) as err:
        collect(HermesClient("http://x/v1", "k", 1, post=post))
    assert err.value.kind == "timeout"


def test_keepalives_do_not_extend_the_first_text_deadline():
    now = [0.0]

    class Resp:
        status_code = 200
        closed = False

        def iter_lines(self, chunk_size=None):
            for _ in range(10):
                now[0] += 4          # each keepalive arrives 4 s later
                yield b": keepalive"
            yield b"data: " + json.dumps({"choices": [{"delta": {"content": "late"}}]}).encode()

        def close(self):
            self.closed = True

    resp = Resp()
    client = HermesClient("http://x/v1", "k", 10, post=lambda *a, **k: resp, clock=lambda: now[0])
    with pytest.raises(HermesError) as err:
        collect(client)
    assert err.value.kind == "timeout" and resp.closed


def test_tool_events_do_not_extend_the_deadline_but_later_text_is_not_cut_off():
    now = [0.0]

    class Resp:
        status_code = 200

        def iter_lines(self, chunk_size=None):
            now[0] += 3
            yield b"data: " + json.dumps({"choices": [{"delta": {"content": "a"}}]}).encode()
            now[0] += 50                      # a long pause after the reply started is allowed
            yield b"data: " + json.dumps({"choices": [{"delta": {"content": "b"}}]}).encode()

        def close(self):
            pass

    got = collect(HermesClient("http://x/v1", "k", 10, post=lambda *a, **k: Resp(), clock=lambda: now[0]))
    assert got == [Text("a"), Text("b")]


def test_error_frame_after_text_raises_hermes(hermes):
    h = hermes(script=[chunk("Partial "), chunk(None, "error", error={"message": "boom", "type": "agent_error"})])
    client = HermesClient(h.url, "k", 5)
    seen = []
    with pytest.raises(HermesError) as err:
        for item in client.stream([{"role": "user", "content": "x"}]):
            seen.append(item)
    assert seen == [Text("Partial ")] and err.value.kind == "hermes" and "boom" in str(err.value)


def test_error_object_without_dict_and_bare_error_finish(hermes):
    h = hermes(script=["data: {\"error\": \"plain text\"}\n\n"])
    with pytest.raises(HermesError, match="plain text"):
        collect(HermesClient(h.url, "k", 5))
    h2 = hermes(script=[chunk(None, "error")])
    with pytest.raises(HermesError) as err:
        collect(HermesClient(h2.url, "k", 5))
    assert err.value.kind == "hermes"


def test_connection_cut_mid_stream_is_a_stream_error():
    import requests

    class Resp:
        status_code = 200

        def iter_lines(self, chunk_size=None):
            yield b"data: " + json.dumps({"choices": [{"delta": {"content": "a"}}]}).encode()
            raise requests.exceptions.ChunkedEncodingError("cut")

        def close(self):
            pass

    client = HermesClient("http://x/v1", "k", 5, post=lambda *a, **k: Resp())
    got = []
    with pytest.raises(HermesError) as err:
        for item in client.stream([]):
            got.append(item)
    assert got == [Text("a")] and err.value.kind == "stream"


def test_read_timeout_mid_stream_is_a_timeout():
    import requests

    class Resp:
        status_code = 200

        def iter_lines(self, chunk_size=None):
            raise requests.exceptions.ReadTimeout("slow")
            yield b""  # pragma: no cover

        def close(self):
            pass

    with pytest.raises(HermesError) as err:
        collect(HermesClient("http://x/v1", "k", 5, post=lambda *a, **k: Resp()))
    assert err.value.kind == "timeout"


def test_closing_the_stream_closes_the_response():
    closed = []

    class Resp:
        status_code = 200

        def iter_lines(self, chunk_size=None):
            yield b"data: " + json.dumps({"choices": [{"delta": {"content": "a"}}]}).encode()
            yield b"data: " + json.dumps({"choices": [{"delta": {"content": "b"}}]}).encode()

        def close(self):
            closed.append(True)

    gen = HermesClient("http://x/v1", "k", 5, post=lambda *a, **k: Resp()).stream([])
    assert next(gen) == Text("a")
    gen.close()
    assert closed == [True]


def test_str_lines_are_accepted():
    class Resp:
        status_code = 200

        def iter_lines(self, chunk_size=None):
            yield "data: " + json.dumps({"choices": [{"delta": {"content": "s"}}]})

        def close(self):
            pass

    assert collect(HermesClient("http://x/v1", "k", 5, post=lambda *a, **k: Resp())) == [Text("s")]


def test_constructor_rejects_bad_config():
    with pytest.raises(ValueError):
        HermesClient("", "k", 5)
    with pytest.raises(ValueError):
        HermesClient("http://x", "k", 0)


@pytest.mark.parametrize("raw,expected", [
    ("abc-123", "stackchan-abc-123"),
    ("a b/c\r\nd", "stackchan-a-b-c-d"),
    ("éé", "stackchan"),
    ("", "stackchan"),
    ("x" * 500, "stackchan-" + "x" * 118),
])
def test_session_header_value_is_safe(raw, expected):
    got = session_header_value("stackchan", raw)
    assert got == expected and len(got) <= 128
