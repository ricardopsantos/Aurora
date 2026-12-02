"""R663: /context keeps a turn that auto-compacted in the middle, and the manual says what Aurora does."""
from aurora import ctxtree, man
from aurora.colors import visible
from aurora.session import Session


def test_r663_a_fold_in_the_middle_of_a_turn(tmp_path, monkeypatch):
    monkeypatch.setenv("AURORA_HOME", str(tmp_path))
    s = Session()
    s.log("user", text="long task", model="m")
    s.log("tool", name="read_file", status="ok")
    s.log("compact", folded=4, used_before=9000, used_after=2000)
    s.log("tool", name="grep\x1b[2J", status="ok")
    s.log("assistant", text="done", model="m", input_tokens=3000, output_tokens=5)
    out = ctxtree.render(s.id)
    assert "no reply logged" not in out and "TOOLS: 2" in out and "\x1b[2J" not in out
    assert out.index("folded 4 messages") < out.index("Turn 1") and "ctx 3" in visible(out).split("\n")[0]
    assert ctxtree.report(type("E", (), {"session": s})(), "²")          # an odd digit is not a number


def test_r663_manual():
    assert "UPPER" not in man.command_man("cost") and "95%" in man.command_man("autocompact")
    assert "not replayed" in man.command_man("resume")
