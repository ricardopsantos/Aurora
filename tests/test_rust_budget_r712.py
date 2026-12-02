"""R712: nothing goes on past a spend limit because an answer is missing, unreadable or late."""
import json
import os
import subprocess
from datetime import date

import pytest

from aurora import gitcommit, rustcore
from aurora.engine import CompactFailed
from aurora.providers.base import TurnResult, side_completion
from tests import loop
from tests.test_core import _FEQuiet, _mk_engine
from tests.test_rust_compat_r482 import _setup, aurora_rs  # noqa: F401


@pytest.mark.parametrize("answer,runs", [(["ok", ""], True), (["warn", "w"], True), (["stop", "x"], False), (None, False), ("ok", False),
                                         ("stop", False), ({}, False), ([], False), (["STOP"], False), ([1], False)])
def test_only_a_clear_answer_lets_the_tools_run(aurora_rs, tmp_path, monkeypatch, answer, runs):  # noqa: F811
    monkeypatch.setenv("AURORA_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    out = tmp_path / "w.txt"
    core = rustcore.Core(aurora_rs, str(loop.write_config("m", False)), "m", bridge=True)
    n = 0
    try:
        core.write({"op": "turn", "messages": [{"role": "user", "content": "hi"}], "prompt": "hi", "auto_approve": True, "max_iterations": 5})
        while (m := core._next(timeout=20)) and m["ev"] != "done":
            if m["ev"] == "provider":
                n += 1
                calls = [{"id": "1", "name": "write_file", "arguments": {"path": str(out), "content": "x"}}] if n == 1 else []
                core.answer({"op": "answer", "id": m["id"], "value": {"result": {"text": "" if calls else "ok", "tool_calls": calls}}})
            elif m["ev"] == "budget":
                core.answer({"op": "answer", "id": m["id"], "value": answer})
        assert m and m["ev"] == "done"
    finally:
        core.close()
    assert out.exists() is runs and n == (2 if runs else 1)


@pytest.fixture
def eng(tmp_path, monkeypatch):
    e = _mk_engine(tmp_path, monkeypatch)
    e.redact_secrets = False
    return e


def test_an_unreadable_ledger_stops_and_is_kept(eng):
    eng.daily_budget = 1.0
    eng._ledger_path().write_text("{broken")
    eng._ledger_add(0.5)
    assert eng.budget_check()[0] == "stop" and eng._ledger_path().read_text() == "{broken"
    eng.daily_budget = 0.0
    assert eng.budget_check()[0] == "ok"


def test_spending_that_cannot_be_written_still_counts(eng, monkeypatch):
    def full(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr("aurora.engine.write_text_atomic", full)
    eng.daily_budget = 1.0
    eng._ledger_add(2.0)
    assert eng.budget_check()[0] == "stop"


@pytest.mark.parametrize("v", ["NaN", "-5", "Infinity"])
def test_odd_numbers_never_lift_the_limit(eng, v):
    eng._ledger_path().write_text('{"%s": %s}' % (date.today().isoformat(), v))
    eng.daily_budget = 1.0
    eng._ledger_add(1.5)
    assert eng.budget_check()[0] == "stop"


def test_side_requests_are_refused_over_the_limit(eng):
    eng.session_budget, eng._cost = 1.0, 2.0
    eng.messages.append({"role": "user", "content": "x"})
    assert "not sent" in eng.quick_ask("q", lambda t: None)
    with pytest.raises(CompactFailed):
        eng.compact_history()
    with pytest.raises(gitcommit.GitError):
        gitcommit.draft_message(eng, "diff", "")


def test_a_quiet_check_leaves_the_warning_for_the_turn(eng):
    eng.session_budget, eng._cost = 1.0, 0.9
    assert eng.budget_check(quiet=True)[0] == "ok" and eng.budget_check()[0] == "warn"


def test_side_completions_and_summaries_are_counted(eng):
    class P:
        on_think = None

        def turn(self, *a):
            return TurnResult(text="t", input_tokens=7, output_tokens=3)

        def cost(self, m, i, o, c):
            return (i + o) / 10
    got = []
    side_completion(P(), "m", "q", spend=lambda *a: got.append(a))
    assert got == [(7, 3, 0)]
    eng.add_spend(P(), "m", 7, 3)
    assert eng._cost == pytest.approx(1.0) and eng.spent_today() == pytest.approx(1.0)


def test_the_headless_core_obeys_the_daily_limit(aurora_rs, tmp_path):  # noqa: F811
    home, work, cfg, env = _setup(tmp_path, "http://127.0.0.1:9/v1")
    s = cfg.read_text()
    cfg.write_text(s.replace("runtime:", "runtime:\n  daily_budget_usd: 1", 1) if "runtime:" in s else s + "\nruntime:\n  daily_budget_usd: 1\n")
    for content in (json.dumps({date.today().isoformat(): 2}), "{broken"):
        (home / "spend.json").write_text(content)
        p = subprocess.run([aurora_rs, "-t", "q", "--yes"], env=dict(os.environ, **env), cwd=work, capture_output=True, text=True, timeout=60)
        assert p.returncode == 1 and "daily spend limit" in p.stderr
