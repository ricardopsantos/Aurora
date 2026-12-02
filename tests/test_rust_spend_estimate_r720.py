"""R720: a reply without usage is counted, and a request that would pass the limit is not started."""
import pytest

from aurora import rustcore
from aurora.providers.base import TurnResult, side_completion, usage_of
from tests import loop
from tests.test_core import _mk_engine
from tests.test_rust_compat_r482 import aurora_rs  # noqa: F401


@pytest.mark.parametrize("stop", ["cancelled", "interrupted", "end_turn"])
def test_the_core_estimates_a_reply_without_usage(aurora_rs, tmp_path, monkeypatch, stop):  # noqa: F811
    monkeypatch.setenv("AURORA_HOME", str(tmp_path))
    core = rustcore.Core(aurora_rs, str(loop.write_config("m", False)), "m", bridge=True)
    got = []
    try:
        core.write({"op": "turn", "messages": [{"role": "user", "content": "a" * 4000}], "prompt": "x", "auto_approve": True, "max_iterations": 2})
        while (m := core._next(timeout=20)) and m["ev"] != "done":
            if m["ev"] == "provider":
                core.answer({"op": "answer", "id": m["id"], "value": {"result": {"text": "b" * 400, "stop_reason": stop, "reasoning_chars": 800}}})
            elif m["ev"] == "event" and m["type"] == "spend":
                got.append(m)
    finally:
        core.close()
    assert got and got[0]["input_tokens"] >= 1000 and got[0]["output_tokens"] == 300


def test_reported_usage_is_used_as_it_is():
    assert usage_of(TurnResult(text="t" * 99, input_tokens=7, output_tokens=3), 9999) == (7, 3, 0)


def test_a_side_completion_without_usage_is_estimated():
    class P:
        on_think = None

        def turn(self, *a):
            self.on_think("z" * 40)
            return TurnResult(text="t" * 40)
    got = []
    side_completion(P(), "m", "q" * 400, spend=lambda *a: got.append(a))
    assert got == [(101, 20, 0)]


class _Priced:
    def cost(self, m, i, o, c=0):
        return i / 1000


def test_a_request_that_would_pass_the_limit_is_stopped(tmp_path, monkeypatch):
    e = _mk_engine(tmp_path, monkeypatch)
    e._provider, e.session_budget, e._cost = _Priced(), 1.0, 0.5
    e._used = 400
    assert e.budget_check()[0] != "stop"
    e._reserved = 0.2
    assert e.budget_check()[0] == "stop"
    e._reserved, e._used = 0.0, 600
    assert e.budget_check()[0] == "stop"
