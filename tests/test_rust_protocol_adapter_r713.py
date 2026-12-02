"""R713: the adapter's half of aurora-core/1, against a scripted core: no aurora-rs is used."""
import sys
import textwrap
import time
import types

import pytest

from aurora import rustcore
from tests.test_core_hang_r703 import _CB

SENT = [{"role": "user", "content": "hi"}]


def _run(tmp_path, monkeypatch, body, cancel=False, **cbs):
    monkeypatch.setattr(rustcore, "_CANCEL_GRACE_S", .5)
    exe = tmp_path / "core"
    exe.write_text(f"#!{sys.executable}\n" + textwrap.dedent("""\
        import json, sys, time
        def put(**m): print(json.dumps(m), flush=True)
        def get(): return json.loads(sys.stdin.readline())
        put(ev="ready", protocol="aurora-core/1", features=["plan", "compact"], tools=[])
        turn = get()
        """) + textwrap.dedent(body))
    exe.chmod(0o755)
    core = rustcore.Core(str(exe), str(tmp_path / "c.yaml"), "m")
    cb = _CB(cancel)
    for k, v in cbs.items():
        setattr(cb, k, v)
    e = types.SimpleNamespace(messages=list(SENT), system="", max_iterations=5, _rust_core=core,
                              context_stats=lambda: types.SimpleNamespace(limit=0), session=types.SimpleNamespace(log=lambda *a, **k: None))
    t0 = time.monotonic()
    try:
        return rustcore._run_on(core, e, None, "m", cb, True), cb, e, core
    finally:
        assert time.monotonic() - t0 < 15
        core.kill()


DONE = 'put(ev="done", messages=turn["messages"] + [{"role": "assistant", "content": "ok"}], turn={})\n'


def test_a_whole_turn(tmp_path, monkeypatch):
    turn, _cb, e, _c = _run(tmp_path, monkeypatch, DONE)
    assert not turn.cancelled and e.messages[-1]["content"] == "ok"


@pytest.mark.parametrize("line", ['put(ev="nope")', 'put(ev="nope", id=1)', 'put(ev="budget")', 'put(ev="approve", id="1")',
                                  'print("x", flush=True)', 'put(a=1)', 'put(ev=["done"])'])
def test_a_message_it_cannot_act_on_ends_the_turn(tmp_path, monkeypatch, line):
    turn, cb, e, core = _run(tmp_path, monkeypatch, line + "\ntime.sleep(60)\n")
    assert turn.cancelled and "cannot be read" in cb.notes[-1] and e.messages == SENT and not core.alive() and e._rust_core is None


@pytest.mark.parametrize("body", ["sys.exit(0)", "sys.exit(3)", 'put(ev="event", type="text", chunk="a")',
                                  'import os; os.kill(os.getpid(), 9)'])
def test_no_done_means_the_history_is_untouched(tmp_path, monkeypatch, body):
    turn, cb, e, _c = _run(tmp_path, monkeypatch, body + "\n", on_text=lambda t: None)
    assert turn.cancelled and "stopped mid-turn" in cb.notes[-1] and e.messages == SENT and e._rust_core is None


def test_a_core_that_dies_before_an_answer_is_written(tmp_path, monkeypatch):
    def slow():
        time.sleep(.5)
        return ("ok", "")
    turn, _cb, e, _c = _run(tmp_path, monkeypatch, 'put(ev="budget", id=1)\nsys.exit(0)\n', budget=slow)
    assert turn.cancelled and e.messages == SENT


def test_an_error_mid_turn_is_not_the_end_of_it(tmp_path, monkeypatch):
    turn, _cb, e, _c = _run(tmp_path, monkeypatch, 'put(ev="error", message="busy: x")\n' + DONE)
    assert not turn.cancelled and e.messages[-1]["content"] == "ok"


def test_a_refused_turn_is_reported_as_not_run(tmp_path, monkeypatch):
    with pytest.raises(rustcore.CoreUnavailable):
        _run(tmp_path, monkeypatch, 'put(ev="error", message="unknown request: x")\ntime.sleep(60)\n')


def test_every_answer_carries_its_questions_id(tmp_path, monkeypatch):
    body = """\
        put(ev="budget", id=41); a = get()
        put(ev="plan", id=42); b = get()
        ok = a == {"op": "answer", "id": 41, "value": ["ok", ""]} and b == {"op": "answer", "id": 42, "value": True}
        put(ev="done", messages=turn["messages"] + [{"role": "assistant", "content": str(ok)}], turn={})
        """
    _t, _cb, e, _c = _run(tmp_path, monkeypatch, body, budget=lambda: ("ok", ""), plan_mode=lambda: True)
    assert e.messages[-1]["content"] == "True"


def test_a_front_end_error_in_an_answer_is_never_an_answer(tmp_path, monkeypatch):
    def broken():
        raise RuntimeError("x")
    with pytest.raises(RuntimeError):
        _run(tmp_path, monkeypatch, 'put(ev="budget", id=1)\nget()\n' + DONE, budget=broken)


def test_cancel_is_sent_once_and_done_ends_it(tmp_path, monkeypatch):
    body = 'm = get()\nput(ev="done", messages=turn["messages"], turn={"cancelled": m == {"op": "cancel"}})\n'
    turn, *_ = _run(tmp_path, monkeypatch, body, cancel=True)
    assert turn.cancelled
