"""R716: both provider clients meet trouble the same way."""
import json
import socket
import subprocess
import threading
import time

import pytest

from aurora.providers.base import MalformedToolCall, ProviderError
from aurora.providers.openai_compat import OpenAICompatProvider
from tests.test_rust_compat_r482 import _records, _run, _setup, aurora_rs  # noqa: F401

OK = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"
LONG = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nContent-Length: 99999\r\n\r\n"


def _d(*events, done=True):
    return b"".join(b"data: " + json.dumps(e).encode() + b"\n\n" for e in events) + (b"data: [DONE]\n\n" if done else b"")


def _delta(**d):
    return {"choices": [{"delta": d}]}


def _call(args, name="read_file", **x):
    return _delta(tool_calls=[{"index": 0, "id": "c1", "function": {"name": name, "arguments": args}, **x}])


USE = {"choices": [], "usage": {"prompt_tokens": 11, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 4}}}
GOOD = OK + _d(_delta(content="fine"), USE)


def _status(code, body, head=b""):
    return b"HTTP/1.1 %d X\r\nContent-Length: %d\r\nConnection: close\r\n%s\r\n" % (code, len(body), head) + body


class Srv:
    """Answers each POST with the next script: bytes, or (bytes, seconds to hang before closing). GETs get 200."""

    def __init__(self, scripts):
        self.scripts, self.posts, self.stop = list(scripts), 0, False
        self.s = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.s.getsockname()[1]}/v1"
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(c,), daemon=True).start()

    def _one(self, c):
        with c:
            buf = b""
            while b"\r\n\r\n" not in buf:
                part = c.recv(65536)
                if not part:
                    return
                buf += part
            head, body = buf.split(b"\r\n\r\n", 1)
            if not head.startswith(b"POST"):
                c.sendall(_status(200, b"{}"))
                return
            n = next((int(h.split(b":")[1]) for h in head.split(b"\r\n") if h.lower().startswith(b"content-length")), 0)
            while len(body) < n:
                body += c.recv(65536)
            self.posts += 1
            item = self.scripts.pop(0) if self.scripts else GOOD
            data, wait = item if isinstance(item, tuple) else (item, 0)
            try:
                c.sendall(data)
                end = time.time() + wait
                while time.time() < end and not self.stop:
                    time.sleep(0.05)
            except OSError:
                pass

    def close(self):
        self.stop = True
        self.s.close()


def _python(scripts, timeout=300):
    srv = Srv(scripts)
    try:
        p = OpenAICompatProvider("local", {"type": "openai", "base_url": srv.url}, timeout)
        try:
            r = p.turn("local", [{"role": "user", "content": "q"}], "", None, lambda t: None, lambda: False)
            return {"text": r.text, "in": r.input_tokens, "out": r.output_tokens, "calls": len(r.tool_calls), "posts": srv.posts}
        except (MalformedToolCall, ProviderError) as e:
            return {"error": type(e).__name__, "posts": srv.posts}
    finally:
        srv.close()


def _rust(exe, tmp_path, scripts, timeout=300):
    srv = Srv(scripts)
    try:
        home, work, cfg, env = _setup(tmp_path, srv.url)
        cfg.write_text(cfg.read_text() + f"  timeout: {timeout}\n")
        p = _run([exe, "-t", "q", "--yes", "--max-steps", "4"], env, work)
        return p, _records(home)[1], srv.posts
    finally:
        srv.close()


TEXT = {
    "cut before anything, then fine": [b"", GOOD],
    "cut after the headers, then fine": [LONG, GOOD],
    "cut twice, then fine": [b"", b"", GOOD],
    "cut after some text": [LONG + _d(_delta(content="half "), done=False), GOOD],
    "cut after text and half a tool call": [LONG + _d(_delta(content="half "), _call('{"pa'), done=False), GOOD],
    "error chunk after text": [OK + _d(_delta(content="half "), {"error": {"message": "overloaded"}}), GOOD],
    "429 then fine": [_status(429, b"slow", b"Retry-After: 0\r\n"), GOOD],
    "no DONE": [OK + _d(_delta(content="fine"), USE, done=False)],
    "text after DONE": [GOOD + _d(_delta(content="late"))],
    "a garbled line": [OK + b"data: {broken\n\n" + _d(_delta(content="fine"), USE)],
    "usage twice": [OK + _d(_delta(content="a"), {"choices": [], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}, USE)],
}


@pytest.mark.parametrize("name", TEXT)
def test_same_text_usage_and_requests(aurora_rs, tmp_path, name):  # noqa: F811
    want = _python(TEXT[name])
    p, recs, posts = _rust(aurora_rs, tmp_path, TEXT[name])
    assert "error" not in want, want
    rec = next(r for r in recs if r["event"] == "assistant")
    cut = want["text"].split("[stream interrupted")[0]       # the two libraries name a cut differently
    assert rec["text"].split("[stream interrupted")[0] == cut and cut, p.stderr
    assert ("[stream interrupted" in rec["text"]) == ("[stream interrupted" in want["text"])
    assert (rec["input_tokens"], rec["output_tokens"], posts) == (want["in"], want["out"], want["posts"])
    assert not any(r["event"] == "tool" for r in recs) and want["calls"] == 0


ERRORS = {
    "cut three times": ([b"", b"", b"", GOOD], 300),
    "error chunk first": ([OK + _d({"error": {"message": "overloaded"}}), GOOD], 300),
    "500": ([_status(500, b"broken"), GOOD], 300),
    "400, context too long": ([_status(400, b'{"error":{"message":"context length exceeded"}}'), GOOD], 300),
    "401": ([_status(401, b"no"), GOOD], 300),
    "429 three times": ([_status(429, b"slow", b"Retry-After: 0\r\n")] * 3 + [GOOD], 300),
    "silent after the headers": ([(OK, 20), GOOD], 1),
}


@pytest.mark.parametrize("name", ERRORS)
def test_same_failure_after_the_same_number_of_requests(aurora_rs, tmp_path, name):  # noqa: F811
    scripts, timeout = ERRORS[name]
    want = _python(scripts, timeout)
    assert want.get("error") == "ProviderError", want
    p, recs, posts = _rust(aurora_rs, tmp_path, scripts, timeout)
    assert p.returncode == 1 and posts == want["posts"], (posts, want, p.stderr)
    assert not any(r["event"] == "assistant" and r["text"] for r in recs) and "provider error" in p.stderr


BAD_CALLS = ['{"pa', "[1]", '"x"', "7"]


@pytest.mark.parametrize("args", BAD_CALLS)
def test_a_tool_call_that_is_not_whole_never_runs(aurora_rs, tmp_path, args):  # noqa: F811
    bad = OK + _d(_call(args))
    assert _python([bad])["error"] == "MalformedToolCall"
    _p, recs, _posts = _rust(aurora_rs, tmp_path, [bad] * 4)
    assert not any(r["event"] == "tool" for r in recs)


def test_a_call_in_pieces_is_put_together(aurora_rs, tmp_path):  # noqa: F811
    first = OK + _d(_call('{"pa'), _delta(tool_calls=[{"index": 0, "function": {"arguments": 'th": "n'}}]),
                    _delta(tool_calls=[{"index": 0, "function": {"arguments": 'o.txt"}'}}]), USE)
    assert _python([first])["calls"] == 1
    _p, recs, _posts = _rust(aurora_rs, tmp_path, [first, GOOD])
    tool = next(r for r in recs if r["event"] == "tool")
    assert tool["args"] == {"path": "no.txt"}


def test_cancel_during_a_stream_returns_soon(aurora_rs, tmp_path):  # noqa: F811
    script = [(OK + _d(_delta(content="half "), _call('{"path": "x"}'), done=False), 60)]
    srv = Srv(script)
    t = time.time()
    try:
        p = OpenAICompatProvider("local", {"type": "openai", "base_url": srv.url})
        r = p.turn("local", [{"role": "user", "content": "q"}], "", None, lambda x: None, lambda: time.time() > t + 1)
    finally:
        srv.close()
    assert r.stop_reason == "cancelled" and not r.tool_calls and time.time() - t < 5
    srv = Srv(script)
    try:
        home, work, _cfg, env = _setup(tmp_path, srv.url)
        proc = subprocess.Popen([aurora_rs, "-t", "q", "--yes"], env=env, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        assert proc.stdout.read(4) == b"half"
        proc.send_signal(2)
        proc.communicate(timeout=10)
    finally:
        srv.close()
    assert proc.returncode == 1 and not any(r["event"] == "tool" for r in _records(home)[1])
