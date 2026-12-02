"""R715, R718: a failure halfway leaves the state before or after, never a success that is not one."""
import json
import os
import subprocess
import sys

import pytest

from aurora import keystore, paths, rewind
from aurora.session import Session
from tests.test_rust_compat_r482 import _Model, _records, _run, _setup, _sse, aurora_rs  # noqa: F401


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("AURORA_HOME", str(h))
    return h


TORN = b'{"ts": "x", "event": "user", "content": "ha'


def test_a_record_after_a_torn_line_is_kept(home):
    s = Session("abc")
    s.log("user", content="one")
    f = home / "sessions" / "abc.jsonl"
    f.write_bytes(f.read_bytes() + TORN)
    s.log("user", content="two")
    assert [r["content"] for r in s.iter_records()] == ["one", "two"]


def test_the_core_keeps_it_too(aurora_rs, tmp_path):  # noqa: F811
    model = _Model([_sse({"content": "one"}), _sse({"content": "two"})])
    try:
        h, work, _cfg, env = _setup(tmp_path, model.url)
        assert _run([aurora_rs, "-t", "a", "--yes"], env, work).returncode == 0
        f = next((h / "sessions").glob("*.jsonl"))
        f.write_bytes(f.read_bytes() + TORN)
        p = _run([aurora_rs, "-t", "b", "--yes", "--resume", f.stem], env, work)
    finally:
        model.close()
    assert p.returncode == 0, p.stderr
    lines = f.read_text().splitlines()
    good = []
    for line in lines:
        try:
            good.append(json.loads(line))
        except ValueError:
            assert line.encode() == TORN
    assert [r["text"] for r in good if r["event"] == "assistant"] == ["one", "two"]


@pytest.mark.parametrize("step", ["fsync", "replace"])
@pytest.mark.parametrize("what", ["config", "keys"])
def test_a_failed_replacement_keeps_the_old_file(home, monkeypatch, step, what):
    f = home / ("config.yaml" if what == "config" else "keys.enc")
    f.write_text("old")

    def boom(*a, **k):
        raise OSError("disk full")
    if what == "keys":
        class Box:
            def encrypt(self, b):
                return b
        monkeypatch.setattr(keystore, "_fernet", lambda p: Box())
    monkeypatch.setattr(paths.os, step, boom)
    with pytest.raises(OSError):
        if what == "config":
            paths.write_text_atomic(f, "new")
        else:
            keystore._encfile_save("pw", {"A": "b"})
    monkeypatch.undo()
    assert f.read_text() == "old"
    assert [p.name for p in f.parent.iterdir() if p.name != "sessions"] == [f.name], "a temporary file was left"


def _killed_writer(home, target):
    """A process killed between the temporary file and the rename."""
    code = ("import os, signal, sys\nfrom aurora import paths\n"
            "paths.os.replace = lambda *a: os.kill(os.getpid(), signal.SIGKILL)\n"
            "paths.write_text_atomic(sys.argv[1], 'new')\n")
    return subprocess.run([sys.executable, "-c", code, str(target)], cwd=os.getcwd()).returncode


def test_a_writer_killed_before_the_rename_keeps_the_old_file(home):
    f = home / "config.yaml"
    f.write_text("old")
    assert _killed_writer(home, f) == -9
    assert f.read_text() == "old"


@pytest.fixture
def tree(home, tmp_path):
    w = tmp_path / "work"
    w.mkdir()
    (w / "a.txt").write_text("v1\n")
    assert rewind.checkpoint("one", str(w))
    (w / "a.txt").write_text("v2\n")
    assert rewind.checkpoint("two", str(w))
    return w


def _refs(w):
    return [e["id"] for e in rewind.entries(str(w))]


def test_a_rewind_that_cannot_save_the_present_changes_nothing(tree, monkeypatch):
    first = _refs(tree)[-1]
    (tree / "a.txt").write_text("not saved anywhere\n")
    monkeypatch.setattr(rewind, "checkpoint", lambda *a, **k: None)
    assert rewind.restore(first, str(tree)).startswith("rewind failed")
    assert (tree / "a.txt").read_text() == "not saved anywhere\n"


def test_a_rewind_stopped_at_the_reset_can_be_repeated_and_undone(tree, monkeypatch):
    first = _refs(tree)[-1]
    (tree / "a.txt").write_text("v3\n")
    real = rewind._git

    def git(cwd, *args, **kw):
        if args[:2] == ("reset", "--hard"):
            raise OSError("killed")
        return real(cwd, *args, **kw)
    monkeypatch.setattr(rewind, "_git", git)
    assert rewind.restore(first, str(tree)).startswith("rewind failed")
    assert (tree / "a.txt").read_text() == "v3\n"
    monkeypatch.setattr(rewind, "_git", real)
    done = rewind.restore(first, str(tree))
    assert (tree / "a.txt").read_text() == "v1\n"
    back = done.split("/rewind ")[1].rstrip(")")
    rewind.restore(back, str(tree))
    assert (tree / "a.txt").read_text() == "v3\n"


def test_an_undo_that_fails_can_be_tried_again(tree, monkeypatch):
    rewind.snapshot_before_write(str(tree / "a.txt"), str(tree))
    (tree / "a.txt").write_text("changed\n")
    real = rewind._atomic_write_bytes

    def boom(*a):
        raise OSError("disk full")
    monkeypatch.setattr(rewind, "_atomic_write_bytes", boom)
    assert rewind.undo(str(tree)).startswith("undo failed")
    assert (tree / "a.txt").read_text() == "changed\n"
    monkeypatch.setattr(rewind, "_atomic_write_bytes", real)
    assert rewind.undo(str(tree)).startswith("undone")
    assert (tree / "a.txt").read_text() == "v2\n"


@pytest.mark.parametrize("step", ["reflog", "gc"])
def test_a_prune_that_stops_halfway_keeps_the_newest(tree, monkeypatch, step):
    real = rewind._git

    def git(cwd, *args, **kw):
        if args[0] == step:
            raise OSError("killed")
        return real(cwd, *args, **kw)
    monkeypatch.setattr(rewind, "_git", git)
    try:
        rewind.prune(str(tree), keep=1)
    except OSError:
        pass
    monkeypatch.setattr(rewind, "_git", real)
    (tree / "a.txt").write_text("v4\n")
    ref = rewind.checkpoint("after", str(tree))
    assert ref and real(tree.resolve(), "fsck", check=False).returncode == 0
    (tree / "a.txt").write_text("v5\n")
    assert rewind.restore(ref, str(tree)).startswith("restored")
    assert (tree / "a.txt").read_text() == "v4\n"


def test_pruning_the_rules_waits_for_a_writer(home):
    """R718: a rule added meanwhile by another Aurora is not lost."""
    import fcntl
    import threading
    from aurora import approve
    approve.save({"run_command": ["git status", "git status"]})
    with open(str(approve._path()) + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        t = threading.Thread(target=approve.prune)
        t.start()
        t.join(0.5)
        assert t.is_alive(), "it did not wait"
        approve.save({"run_command": ["git status", "git status", "git log"]})
    t.join(10)
    assert approve.load()["run_command"] == ["git status", "git log"]
