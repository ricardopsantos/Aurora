"""R709: checkpoints survive a killed or cancelled Aurora."""
import os
import shutil
import signal
import subprocess
import time

from tests.test_rust_compat_r482 import _Model, _run, _setup, _sse, _write_call, aurora_rs  # noqa: F401
from tests.test_rust_rewind_r494 import _cmd_call, _log, _shadow


def _write(exe, env, work, text, label):
    model = _Model([_write_call("note.txt", text), _sse({"content": "ok"})])
    try:
        cfg = env["AURORA_CONFIG"]
        s = open(cfg).read()
        base = next(line for line in s.splitlines() if "base_url" in line)
        open(cfg, "w").write(s.replace(base, f"    base_url: {model.url}"))
        p = _run([exe, "-t", label, "--yes"], env, work)
    finally:
        model.close()
    assert p.returncode == 0, p.stderr


def _ready(aurora_rs, tmp_path):  # noqa: F811
    home, work, _cfg, env = _setup(tmp_path, "http://127.0.0.1:9/v1")
    (work / "note.txt").write_text("v0\n")
    _write(aurora_rs, env, work, "v1\n", "first")
    return home, work, env


def test_a_lock_left_by_a_killed_checkpoint_does_not_stop_later_ones(aurora_rs, tmp_path, monkeypatch):  # noqa: F811
    home, work, env = _ready(aurora_rs, tmp_path)
    gd = _shadow(home)
    lock = gd / "index.lock"
    lock.write_bytes(b"")
    os.utime(lock, (time.time() - 3600,) * 2)
    (work / "other.txt").write_text("mine\n")
    _write(aurora_rs, env, work, "v2\n", "second")
    assert _log(gd, work) == ["[write_file] second", "[write_file] first"]
    monkeypatch.setenv("AURORA_HOME", str(home))
    from aurora import rewind
    rewind.undo(str(work))
    assert (work / "note.txt").read_text() == "v1\n"


def test_a_lock_in_use_is_left_alone(aurora_rs, tmp_path):  # noqa: F811
    home, work, env = _ready(aurora_rs, tmp_path)
    lock = _shadow(home) / "index.lock"
    lock.write_bytes(b"")
    _write(aurora_rs, env, work, "v2\n", "second")
    assert lock.exists() and (work / "note.txt").read_text() == "v2\n"


def test_a_repository_whose_creation_was_interrupted(aurora_rs, tmp_path):  # noqa: F811
    home, work, env = _ready(aurora_rs, tmp_path)
    gd = _shadow(home)
    shutil.rmtree(gd / "objects")
    shutil.rmtree(gd / "refs")
    (gd / "info" / "exclude").unlink()
    (work / "node_modules").mkdir()
    (work / "node_modules" / "x.js").write_text("x")
    _write(aurora_rs, env, work, "v2\n", "second")
    _write(aurora_rs, env, work, "v3\n", "third")
    assert "[write_file] third" in _log(gd, work)
    tree = subprocess.run(["git", "--git-dir", str(gd), "ls-tree", "-r", "--name-only", "HEAD"], capture_output=True, text=True).stdout
    assert "node_modules" not in tree


def test_killed_while_a_command_runs_the_checkpoint_is_there(aurora_rs, tmp_path):  # noqa: F811
    model = _Model([_cmd_call("echo broken > note.txt; touch started; sleep 60")])
    home, work, _cfg, env = _setup(tmp_path, model.url)
    (work / "note.txt").write_text("v0\n")
    p = subprocess.Popen([aurora_rs, "-t", "go", "--yes"], env=env, cwd=work, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        end = time.monotonic() + 60
        while not (work / "started").exists() and time.monotonic() < end:
            time.sleep(.05)
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        model.close()
    gd = _shadow(home)
    shown = subprocess.run(["git", "--git-dir", str(gd), "show", "HEAD:note.txt"], capture_output=True, text=True)
    assert shown.stdout == "v0\n"
    _write(aurora_rs, env, work, "v2\n", "after")
    assert _log(gd, work)[0] == "[write_file] after"
