"""R703: a core that hangs, stops reading or sends nonsense ends the turn; it never holds it."""
import time
import types

import pytest

from aurora import rustcore

READY = """echo '{"ev":"ready","protocol":"aurora-core/1","features":["plan","compact"],"tools":[]}'\n"""


class _CB:
    def __init__(self, cancel):
        self.notes, self._cancel = [], cancel

    def __getattr__(self, name):
        return None

    def cancelled(self):
        return self._cancel

    def notify(self, text):
        self.notes.append(text)


def _go(tmp_path, monkeypatch, body, cancel, text="hi"):
    monkeypatch.setattr(rustcore, "_CANCEL_GRACE_S", 0.5)
    exe = tmp_path / "core"
    exe.write_text("#!/bin/sh\n" + READY + body)
    exe.chmod(0o755)
    core = rustcore.Core(str(exe), str(tmp_path / "config.yaml"), "m")
    cb = _CB(cancel)
    e = types.SimpleNamespace(messages=[{"role": "user", "content": text}], system="", max_iterations=5,
                              context_stats=lambda: types.SimpleNamespace(limit=0), _rust_core=core)
    t0 = time.monotonic()
    try:
        return rustcore._run_on(core, e, None, "m", cb, True), cb, e, core
    finally:
        assert time.monotonic() - t0 < 10
        assert not core.alive()
        assert e.messages == [{"role": "user", "content": text}] and e._rust_core is None


def test_a_silent_core_is_killed_after_a_cancel(tmp_path, monkeypatch):
    turn, cb, _e, _core = _go(tmp_path, monkeypatch, "exec sleep 60\n", True)
    assert turn.cancelled and "did not stop" in cb.notes[-1]


@pytest.mark.parametrize("line", ["not json", "[1]", "{}", '{"ev":'])
def test_a_line_that_is_not_a_message_ends_the_turn(tmp_path, monkeypatch, line):
    turn, cb, _e, _core = _go(tmp_path, monkeypatch, f"read x; echo '{line}'; exec sleep 60\n", False)
    assert turn.cancelled and "cannot be read" in cb.notes[-1]


def test_a_core_that_never_reads_the_turn_can_be_cancelled(tmp_path, monkeypatch):
    with pytest.raises(rustcore.CoreUnavailable):
        _go(tmp_path, monkeypatch, "exec sleep 60\n", True, text="x" * 2_000_000)


def test_a_message_over_the_limit_ends_the_turn(tmp_path, monkeypatch):
    """R705"""
    monkeypatch.setattr(rustcore, "_MAX_LINE", 200)
    body = "read x; printf '{\"ev\":\"event\",\"type\":\"text\",\"chunk\":\"%0500d\"}\\n' 1; exec sleep 60\n"
    turn, cb, _e, _core = _go(tmp_path, monkeypatch, body, False)
    assert turn.cancelled and "cannot be read" in cb.notes[-1]


def test_the_core_ends_the_turn_on_an_unreadable_answer(tmp_path):
    """R705: with the real core; the bridged model request would otherwise wait for its answer for ever."""
    from tests import loop
    exe = rustcore.binary()
    if exe is None:
        pytest.skip("no aurora-rs")
    cfg = loop.write_config("m", False)
    core = rustcore.Core(exe, str(cfg), "m", bridge=True)
    try:
        core.write({"op": "turn", "messages": [{"role": "user", "content": "hi"}], "prompt": "hi"})
        while (m := core._next(timeout=20)) and m.get("ev") != "provider":
            pass
        assert m and m["ev"] == "provider"
        core.proc.stdin.write("{broken\n")
        core.proc.stdin.flush()
        seen = []
        while (m := core._next(timeout=20)) is not None and m != {}:
            seen.append(m["ev"])
        assert "error" in seen and seen[-1] == "done"
    finally:
        core.close()
