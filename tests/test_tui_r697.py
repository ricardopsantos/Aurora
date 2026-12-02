"""R697: terminal UI faults found by reading tui.py in full."""
import threading
import time

import pytest
from prompt_toolkit.filters import to_filter

from aurora import tui

from .test_tui import _FakeEngine, _mouse_up, _press_enter


@pytest.fixture
def t(monkeypatch):
    monkeypatch.setattr(tui.Tui, "_cols", lambda self: 120)
    x = tui.Tui(_FakeEngine())
    x.input.buffer.complete_while_typing = to_filter(False)
    return x


def _wait(cond):
    end = time.monotonic() + 3
    while not cond() and time.monotonic() < end:
        time.sleep(0.01)
    assert cond()


def _bg(fn, *a):
    out = []
    th = threading.Thread(target=lambda: out.append(fn(*a)), daemon=True)
    th.start()
    return th, out


def test_think_row_click_and_scroll_hold_after_eviction(t):
    t._SCROLLBACK_MAX_LINES, t._SCROLLBACK_KEEP_LINES = 50, 12
    t.append("x\n" * 45)
    t.begin_think()
    t.think_chunk("why")
    t.finish_think()
    t._fragments()
    t._follow, t._scroll_y = False, 45          # looking at the think row
    t.append_side("y\n" * 8)
    frags = t._fragments()
    assert t._scroll_y == 0                     # still that row
    [f[2] for f in frags if len(f) > 2][0](_mouse_up())
    assert "click to hide" in "".join(f[1] for f in t._fragments())


def test_cursor_never_passes_the_text(t):
    t.append("x\n" * 5)
    t._fragments()
    t._follow, t._scroll_y = False, 40
    assert t._cursor().y <= t._pad() + t._nlines


def test_clear_drops_the_selection_and_follows(t):
    t.append("hello\n")
    t._sel_frozen, t._follow = ((0, 0), (0, 5)), False
    t.clear_screen()
    assert t._sel_frozen is None and t._follow


def test_copy_click_leaves_a_pending_approval(t):
    th, out = _bg(t.select_menu, "Approve?", [("a", "a"), ("d", "d")])
    _wait(lambda: t._menu_options)
    t._copy_menu_click()(_mouse_up())
    assert t._menu_prompt == "Approve?"
    t._resolve_menu(1)
    th.join(3)
    assert out == ["d"]


def test_draft_stays_out_of_a_question_and_comes_back(t):
    t.input.buffer.text = "my draft"
    t._open_ui_menu("Cancel this?", [("continue", "n")], lambda k: None)
    th, out = _bg(t.ask, "comment:")
    _wait(lambda: t._question)
    t._resolve_menu(0)
    assert t.input.buffer.text == ""
    t._answers.put("ok")
    th.join(3)
    assert out == ["ok"] and t.input.buffer.text == "my draft"


def test_draft_survives_a_menu_replacing_a_confirm(t):
    t.input.buffer.text = "my draft"
    t._open_ui_menu("Cancel this?", [("continue", "n")], lambda k: None)
    th, _ = _bg(t.select_menu, "A?", [("a", "a")])
    _wait(lambda: t._menu_prompt == "A?")
    t._resolve_menu(0)
    th.join(3)
    assert t.input.buffer.text == "my draft"


@pytest.mark.parametrize("busy", [True, False])
def test_cancel_only_reaches_running_work(t, busy):
    t._busy = busy
    t._resolve_cancel_menu("cancel")
    assert t.fe.cancel_event.is_set() is busy


@pytest.mark.parametrize("force", [True, False])
def test_bang_line_while_busy_is_a_shell_line(t, force):
    t._busy = True
    t._route_submitted_line("!ls", force)
    assert t._side_inbox.get_nowait() == ("bash", "ls") and t._inbox.empty()


def test_enter_answers_a_question_in_multiline(t):
    t.engine.multiline, t._question = True, "key: "
    t.input.buffer.text = "abc"
    _press_enter(t)
    assert t._answers.get_nowait() == "abc"


def test_backslash_n_is_kept_outside_prompts(t):
    t._bash_mode = True
    t.input.buffer.text = r"sed 's/a\n/b/'"
    _press_enter(t)
    assert t._inbox.get_nowait() == r"!sed 's/a\n/b/'"
    t._bash_mode, t._question, t._secret = False, "pw: ", True
    t.input.buffer.text = r"p\nw"
    _press_enter(t)
    assert t._answers.get_nowait() == r"p\nw"
    t._question, t._secret = None, False
    t.input.buffer.text = r"a\nb"
    _press_enter(t)
    assert t._inbox.get_nowait() == "a\nb"


def test_nano_keeps_crlf(t, tmp_path):
    p = tmp_path / "a.txt"
    p.write_bytes(b"a\r\nb\r\n")
    t.open_nano(p)
    assert not t._nano_dirty()
    t._editor_area.buffer.text = "X" + t._editor_area.buffer.text
    assert t._nano_save()
    assert p.read_bytes() == b"Xa\r\nb\r\n"
