"""R657: second deep review: what each fix guards."""
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from aurora import approve, headless, keystore, rewind, session, tui
from tests import pypatch as patch
from tests.test_tui import t  # noqa: F401  (fixture)

REPO = Path(__file__).resolve().parent.parent
BIN = os.environ.get("AURORA_RS") or str(REPO / "target" / "release" / "aurora-rs")
rust = pytest.mark.skipif(not Path(BIN).exists(), reason="aurora-rs not built")


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("AURORA_HOME", str(h))
    return h


@rust
@pytest.mark.parametrize("fill", ["word " * 600_000, "line of text\n" * 230_000, "x" * 3_000_000])
def test_rust_masks_a_secret_at_the_end_of_a_large_text(fill):
    url, env = "post" + "gres://admin:S3cretPw@db/x", "MY_API_" + "KEY=hunter2hunter2"
    r = subprocess.run([BIN, "--secrets-oracle"], input=json.dumps([f"{fill}\n{url}\n{env}\n"]),
                       capture_output=True, text=True, timeout=60)
    red = json.loads(r.stdout)[0]["redacted"]
    assert "S3cretPw" not in red and "hunter2hunter2" not in red


@rust
def test_rust_config_expands_merge_keys(tmp_path):
    c = tmp_path / "c.yaml"
    c.write_text("base: &b {type: openai, base_url: http://x}\nproviders:\n  p:\n    <<: *b\n    api_key_env: K\n")
    r = subprocess.run([BIN, "--config", str(c), "--dump-config"], capture_output=True, text=True, timeout=20)
    assert json.loads(r.stdout)["providers"]["p"] == {"type": "openai", "base_url": "http://x", "api_key_env": "K"}


def _repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=r, check=True)
    (r / "a").write_text("a")
    subprocess.run(["git", "add", "a"], cwd=r, check=True)
    (r / "junk").write_text("j")
    return r


def test_a_checkpoint_never_touches_the_users_index(home, tmp_path, monkeypatch):
    r = _repo(tmp_path)
    monkeypatch.setenv("GIT_INDEX_FILE", str(r / ".git" / "index"))
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(r / ".git" / "objects"))
    assert rewind.checkpoint("x", str(r))
    monkeypatch.delenv("GIT_INDEX_FILE")
    monkeypatch.delenv("GIT_OBJECT_DIRECTORY")
    assert subprocess.run(["git", "ls-files"], cwd=r, capture_output=True, text=True).stdout.split() == ["a"]


def test_a_global_hook_does_not_switch_rewind_off(home, tmp_path, monkeypatch):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    (hooks / "pre-commit").write_text("#!/bin/sh\nexit 1\n")
    (hooks / "pre-commit").chmod(0o755)
    gc = tmp_path / "gitconfig"
    gc.write_text(f"[core]\n\thooksPath = {hooks}\n\tautocrlf = input\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(gc))
    d = tmp_path / "w"
    d.mkdir()
    (d / "f").write_bytes(b"a\r\nb\r\n")
    assert rewind.checkpoint("x", str(d))
    assert rewind._git(d, "cat-file", "-s", "HEAD:f").stdout.strip() == "6"      # not converted


@pytest.mark.parametrize("ch", ["\x0c", "\u2028", "\x85"])
def test_a_patch_line_ends_at_a_newline_only(ch):
    out = patch.apply(f"a\nx{ch}y\nb\n", patch.parse(f"@@ -1,3 +1,3 @@\n a\n x{ch}y\n-b\n+c\n"))
    assert (out[0] if isinstance(out, tuple) else out) == f"a\nx{ch}y\nc\n"


@pytest.mark.parametrize("text", ["run_command: rm\n", "run_command: [yes]\n", "run_command: [123]\n"])
def test_a_denylist_rule_that_cannot_match_blocks_instead_of_being_ignored(home, text):
    (home / "denylist.yaml").write_text(text)
    with pytest.raises(approve.ApproveLoadError):
        approve.load_deny()


def test_an_empty_bucket_is_not_an_error(home):
    (home / "denylist.yaml").write_text("run_command:\nwrite_file: ['/x/*']\n")
    assert approve.load_deny() == {"write_file": ["/x/*"]}


def test_json_results_go_with_their_own_parallel_call():
    import io
    fe = headless.HeadlessFrontend.__new__(headless.HeadlessFrontend)
    fe.calls, fe._tools, fe.err = [], 0, io.StringIO()
    for p in ("a", "b"):
        fe.on_tool_start("read_file", {"path": p})
    fe.on_tool_result("read_file", "A")
    fe.on_tool_result("read_file", "B")
    assert [(c["args"]["path"], c["result"]) for c in fe.calls] == [("a", "A"), ("b", "B")]


def test_a_lone_surrogate_does_not_lose_the_record(home):
    s = session.Session()
    s.log("assistant", text="a\ud83d b")
    assert s.records()[0]["text"] == "a? b"
    assert stat.S_IMODE(home.stat().st_mode) & 0o077 == 0


def test_the_extension_host_survives_bad_text_and_sys_exit(tmp_path):
    from aurora.exthost import Client
    (tmp_path / "e.py").write_text(
        "import sys\nSPEC=[{'name':n,'description':'','parameters':{}} for n in ('bad','leave','ok')]\n"
        "RUNNERS={'bad':lambda:'x\\udcff','leave':lambda:sys.exit(3),'ok':lambda:'fine'}\n")
    c = Client(env={**os.environ, "PYTHONPATH": str(REPO)})
    try:
        c.request("initialize", {"protocol": "aurora-ext/1", "paths": [str(tmp_path / "e.py")]})
        assert c.request("tools/call", {"name": "bad", "arguments": {}})["result"]["output"] == "x?"
        assert c.request("tools/call", {"name": "leave", "arguments": {}})["result"]["is_error"]
        assert c.request("tools/call", {"name": "ok", "arguments": {}})["result"]["output"] == "fine"
    finally:
        c.close()


def test_clearing_a_key_does_not_hang_on_a_locked_keyring(home, monkeypatch):
    import time
    import types
    fake = types.SimpleNamespace(get_password=lambda *a: time.sleep(30), delete_password=lambda *a: None)
    monkeypatch.setitem(sys.modules, "keyring", fake)
    monkeypatch.setenv("AURORA_KEYRING_TIMEOUT", "0.2")
    monkeypatch.setattr(keystore, "_keyring_stuck", False)
    t0 = time.monotonic()
    assert keystore.clear_key("X") == []
    assert time.monotonic() - t0 < 5


def test_a_second_keypress_on_a_closed_menu_does_not_answer_the_next(t):  # noqa: F811
    import threading
    t._answers.put("y")                       # left over from a double Enter
    got = []
    th = threading.Thread(target=lambda: got.append(t.select_menu("Approve?", [("y", "Yes"), ("n", "No")])), daemon=True)
    th.start()
    th.join(0.5)
    assert th.is_alive() and not got          # still waiting for a real answer
    t._resolve_menu(1)
    th.join(5)
    assert got == ["n"]


def test_the_attach_button_has_its_name():
    js = (REPO / "aurora" / "web" / "app.js").read_text(encoding="utf-8")
    line = next(l for l in js.splitlines() if "clip.setAttribute('aria-label', 'Attach files')" in l)
    assert line.startswith("clip.title")      # not inside a comment
