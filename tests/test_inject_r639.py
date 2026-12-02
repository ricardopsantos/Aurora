"""R639/R640: lines injected mid-turn reach the model, from a key macOS passes on or a click."""
import pytest

from aurora.providers.base import ToolCall, TurnResult
from tests.test_core import FakeProvider, _cb
from tests.test_rust_compat_r482 import aurora_rs  # noqa: F401
from tests.test_rust_loop_r507 import _turn, rs  # noqa: F401
from tests.test_tui import _mouse_up, t  # noqa: F401


def _prov(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("x\n")
    return FakeProvider([TurnResult(tool_calls=[ToolCall("1", "read_file", {"path": str(f)})]),
                         TurnResult(text="ok", stop_reason="end")])


@pytest.mark.parametrize("core", ["rust"])
def test_steer_reaches_the_model(core, tmp_path, rs):  # noqa: F811
    log, notes = [], ["prefer rg", "skip tests"]
    cb = _cb(log=log)

    def take():
        out, notes[:] = list(notes), []
        return out
    cb.steer = take
    _t, msgs = _turn(core, tmp_path, _prov(tmp_path), cb)
    assert "[user guidance: prefer rg / skip tests]" in str(msgs)
    assert ("notify", "steer delivered (2 lines typed mid-turn)") in log


def test_undelivered_lines_stay_queued(tmp_path, rs):  # noqa: F811
    taken = []
    cb = _cb(log=[])
    cb.steer = lambda: taken.append(1) or []
    _turn("rust", tmp_path, FakeProvider([TurnResult(text="ok", stop_reason="end")]), cb)
    assert taken == []          # no tool round: the front end keeps the lines


def test_a_turn_without_steer_is_not_asked(tmp_path, rs):  # noqa: F811
    cb = _cb(log=[])
    cb.steer = None
    _t, msgs = _turn("rust", tmp_path, _prov(tmp_path), cb)
    assert "user guidance" not in str(msgs)


def _click(t):  # noqa: F811
    frags = [f for f in t._fragments() if len(f) > 2 and "injects into the running turn" in f[1]]
    return frags[-1][2]


def test_click_injects_only_that_line(t):  # noqa: F811
    t._busy = True
    t._route_submitted_line("first")
    t._route_submitted_line("second")
    assert "Ctrl+G" in "".join(f[1] for f in t._fragments())
    h = _click(t)
    h(_mouse_up())
    assert t.engine.take_steer() == ["second"]
    assert list(t._inbox.queue) == ["first"]
    h(_mouse_up())
    assert t.engine.take_steer() == []


@pytest.mark.parametrize("busy", [True, False])
def test_click_after_the_line_left_the_queue_injects_nothing(t, busy):  # noqa: F811
    t._busy = True
    t._route_submitted_line("first")
    t._inbox.get_nowait()
    t._busy = busy
    _click(t)(_mouse_up())
    assert t.engine.take_steer() == []
    assert "no longer queued" in "".join(f[1] for f in t._fragments())


@pytest.mark.parametrize("raw", ["\x07", "\x00", "\x1b[13;5u"])
def test_inject_keys_act_on_the_queue(t, raw):  # noqa: F811
    from prompt_toolkit.input.vt100_parser import Vt100Parser
    keys = []
    Vt100Parser(lambda k: keys.append(k.key)).feed_and_flush(raw)
    t._busy = True
    t._route_submitted_line("first")
    b = [b for b in t.app.key_bindings.get_bindings_for_keys(tuple(keys)) if b.filter()]
    assert b

    class _Event:
        app = t.app
    b[-1].handler(_Event())
    assert t.engine.take_steer() == ["first"]
