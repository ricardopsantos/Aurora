"""R713: the server's half of aurora-core/1, spoken by hand: nothing of rustcore.py is used."""
import json
import os
import queue
import signal
import subprocess
import threading
import time

import pytest

from tests.loop import write_config
from tests.test_rust_compat_r482 import aurora_rs  # noqa: F401


class Server:
    def __init__(self, exe, tmp_path):
        home = tmp_path / "home"
        home.mkdir()
        self.work = tmp_path
        self.p = subprocess.Popen([exe, "--core", "--provider-bridge", "--config", str(write_config("m", False)), "--model", "m"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=tmp_path,
                                  env=dict(os.environ, AURORA_HOME=str(home), AURORA_EXT_QUIET="1"))
        self.q = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        assert self.get()["ev"] == "ready"

    def _read(self):
        for line in self.p.stdout:
            self.q.put(json.loads(line))
        self.q.put(None)

    def get(self, timeout=30):
        return self.q.get(timeout=timeout)

    def until(self, ev):
        while (m := self.get()) is not None:
            if m["ev"] == ev:
                return m
        raise AssertionError(f"closed before {ev}")

    def raw(self, line: bytes):
        self.p.stdin.write(line + b"\n")
        self.p.stdin.flush()

    def send(self, **m):
        self.raw(json.dumps(m).encode())

    def turn(self, **k):
        self.send(op="turn", messages=[{"role": "user", "content": "hi"}], prompt="hi", max_iterations=5, **k)
        return self.until("provider")

    def reply(self, m, *calls, text="ok"):
        self.send(op="answer", id=m["id"], value={"result": {"text": "" if calls else text, "tool_calls": [
            {"id": str(i), "name": n, "arguments": a} for i, (n, a) in enumerate(calls)]}})

    def finish(self):
        self.reply(self.turn())
        return self.until("done")


@pytest.fixture
def s(aurora_rs, tmp_path):  # noqa: F811
    srv = Server(aurora_rs, tmp_path)
    yield srv
    srv.p.kill()
    srv.p.wait()


@pytest.mark.parametrize("line", [b"{broken", b"[1]", b"5", b"{}", b'{"op":7}', b"\xff\xfe", b'{"op":"nope"}'])
def test_idle_a_bad_request_is_answered_and_the_core_stays(s, line):
    s.raw(line)
    assert s.until("error")
    assert s.finish()["messages"][-1]["content"] == "ok"


def test_idle_stray_answers_chunks_and_cancels_do_nothing(s):
    s.send(op="answer", id=99, value="y")
    s.send(op="cancel")
    assert not s.finish()["turn"]["cancelled"]


@pytest.mark.parametrize("line", [b"{broken", b"[1]", b"{}", b"\xff"])
def test_running_an_unreadable_line_ends_turn_and_core(s, line):
    s.turn()
    s.raw(line)
    assert s.until("error") and s.until("done")["turn"]["cancelled"]
    assert s.p.wait(20) == 0


def test_running_a_second_turn_is_refused_and_the_first_goes_on(s):
    m = s.turn()
    s.send(op="turn", messages=[], prompt="")
    assert "busy" in s.until("error")["message"]
    s.reply(m)
    assert not s.until("done")["turn"]["cancelled"]


def test_unknown_and_duplicate_answers_never_answer_another_question(s):
    out = s.work / "w.txt"
    s.reply(s.turn(), ("write_file", {"path": str(out), "content": "x"}))
    b = s.until("budget")
    s.send(op="answer", id=b["id"] + 1, value="y")          # ahead of the question it would answer
    s.send(op="answer", id=b["id"], value=["ok", ""])
    s.send(op="answer", id=b["id"], value=["stop", ""])     # the first one counts
    a = s.until("approve")
    assert not out.exists()
    s.send(op="answer", id=a["id"], value="n")
    s.send(op="answer", id=a["id"], value="y")
    s.send(op="answer", id="x", value="y")
    s.reply(s.until("provider"))
    s.until("done")
    assert not out.exists()


@pytest.mark.parametrize("value", [None, {}, [], 5, True, "yes", ["", ""]])
def test_an_unreadable_approval_is_a_refusal(s, value):
    out = s.work / "w.txt"
    s.reply(s.turn(), ("write_file", {"path": str(out), "content": "x"}))
    s.send(op="answer", id=s.until("budget")["id"], value=["ok", ""])
    s.send(op="answer", id=s.until("approve")["id"], value=value)
    s.until("done")
    assert not out.exists()


def _cancelled(s):
    s.send(op="cancel")
    t0 = time.monotonic()
    d = s.until("done")
    assert d["turn"]["cancelled"] and time.monotonic() - t0 < 10
    assert not s.finish()["turn"]["cancelled"]               # back to idle
    return d


def test_cancel_while_streaming(s):
    s.turn()
    s.send(op="provider_chunk", kind="text", chunk="he")
    s.until("event")
    _cancelled(s)


def test_cancel_while_a_tool_runs(s):
    s.reply(s.turn(auto_approve=True), ("run_command", {"command": "sleep 60"}))
    s.send(op="answer", id=s.until("budget")["id"], value=["ok", ""])
    while s.until("event")["type"] != "tool_start":
        pass
    time.sleep(.3)
    d = _cancelled(s)
    asked = [c["id"] for m in d["messages"] for c in m.get("tool_calls") or []]
    assert asked and asked == [m["tool_call_id"] for m in d["messages"] if m["role"] == "tool"]


@pytest.mark.parametrize("at", ["budget", "approve"])
def test_cancel_while_a_question_waits(s, at):
    out = s.work / "w.txt"
    s.reply(s.turn(), ("write_file", {"path": str(out), "content": "x"}))
    b = s.until("budget")
    if at == "approve":
        s.send(op="answer", id=b["id"], value=["ok", ""])
        s.until("approve")
    _cancelled(s)
    assert not out.exists()


@pytest.mark.parametrize("how", ["eof", "shutdown", "term"])
def test_the_front_end_leaves_mid_turn(s, how):
    s.turn()
    if how == "term":
        s.p.send_signal(signal.SIGTERM)
    else:
        if how == "shutdown":
            s.send(op="shutdown")
        else:
            s.p.stdin.close()
        assert s.until("done")["turn"]["cancelled"]
    s.p.wait(20)


def test_a_front_end_gone_while_a_question_waits_runs_nothing(s):
    out = s.work / "w.txt"
    s.reply(s.turn(auto_approve=True), ("write_file", {"path": str(out), "content": "x"}))
    s.until("budget")
    s.p.stdin.close()
    s.p.wait(20)
    assert not out.exists()


def test_a_large_message_passes(s):
    m = s.turn()
    s.reply(m, text="x" * 5_000_000)
    assert len(s.until("done")["messages"][-1]["content"]) == 5_000_000
