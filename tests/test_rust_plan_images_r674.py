"""R674: plan mode and turns with pictures run on the Rust loop."""
import json
import stat
import sys

import pytest

from aurora import rustcore
from tests.test_rust_compat_r482 import (_Model, _records, _setup, _sse, _tool_call,  # noqa: F401
                                         _write_call, aurora_rs)
from tests.test_rust_core_r499 import KEYS, _FE, _strip

PIXEL = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="


def _turns(aurora_rs, tmp_path, monkeypatch, replies, prepare, sends=("go",), allow=None, images=None):
    got = {}
    for core in ("rust",):
        model = _Model(list(replies))
        e = None
        try:
            home, work, cfg, env = _setup(tmp_path / core, model.url)
            for k, v in env.items():
                monkeypatch.setenv(k, v)
            monkeypatch.setenv("AURORA_RS", aurora_rs)
            monkeypatch.chdir(work)
            (work / "seen.txt").write_text("hello\n")
            if allow:
                (home / "allowlist.yaml").write_text(allow)
            from aurora.engine import Engine
            e = Engine(str(cfg))
            fe = _FE("y")
            prepare(e, fe)
            for i, text in enumerate(sends):
                e.send(text, fe, **({"images": images} if images and i == 0 else {}))
            assert e.__dict__.get("_rust_core") is not None, fe.seen
        finally:
            if e is not None and getattr(e, "_rust_core", None):
                e._rust_core.close()
            model.close()
        _sid, recs, _ = _records(home)
        got[core] = {"records": [{k: r[k] for k in KEYS if k in r} for r in recs if r["event"] not in ("session", "meta")],
                     "front end": [s for s in fe.seen if s[0] != "notify"],
                     "requests": [_strip(r) for r in model.requests],
                     "written": sorted(p.name for p in work.iterdir())}
    return got["rust"]


def _plan_on(e, fe):
    e.plan_mode = True


def test_r674_plan_mode_refuses_writes_and_commands_but_reads(aurora_rs, tmp_path, monkeypatch):  # noqa: F811
    replies = [_write_call("note.txt", "x\n"), _tool_call("run_command", {"command": "touch ran.txt"}, "c1"),
               _tool_call("read_file", {"path": "seen.txt"}, "c2"), _sse({"content": "here is the plan"})]
    got = _turns(aurora_rs, tmp_path, monkeypatch, replies, _plan_on)
    assert got["written"] == ["seen.txt"]
    assert not [s for s in got["front end"] if s[0] == "approve"]
    assert [r["decision"] for r in got["records"] if r["event"] == "approval"] == ["plan_mode", "plan_mode"]
    assert any(s[0] == "result" and "hello" in s[2] for s in got["front end"])


def test_r674_plan_mode_beats_an_allow_rule_and_auto_approve(aurora_rs, tmp_path, monkeypatch):  # noqa: F811
    def prepare(e, fe):
        e.plan_mode, e.auto_approve = True, True
    got = _turns(aurora_rs, tmp_path, monkeypatch, [_tool_call("run_command", {"command": "touch ran.txt"}), _sse({"content": "ok"})],
                 prepare, allow="run_command:\n  - touch ran.txt\n")
    assert got["written"] == ["seen.txt"]


def test_r674_plan_mode_switched_on_during_a_turn_holds(aurora_rs, tmp_path, monkeypatch):  # noqa: F811
    def prepare(e, fe):
        real = fe.on_tool_result

        def on_result(name, output):
            real(name, output)
            e.plan_mode = True
        fe.on_tool_result = on_result
    got = _turns(aurora_rs, tmp_path, monkeypatch, [_write_call("first.txt", "1\n"), _write_call("second.txt", "2\n"), _sse({"content": "ok"})],
                 prepare)
    assert got["written"] == ["first.txt", "seen.txt"]


def test_r674_pictures_reach_the_model_on_the_rust_loop(aurora_rs, tmp_path, monkeypatch):  # noqa: F811
    got = _turns(aurora_rs, tmp_path, monkeypatch, [_sse({"content": "a dot"}), _sse({"content": "still a dot"})],
                 lambda e, fe: None, sends=("what is it?", "again?"), images=[PIXEL])
    for request in got["requests"]:
        user = next(m for m in request if m["role"] == "user")
        assert user["content"][1] == {"type": "image_url", "image_url": {"url": PIXEL}}
    assert PIXEL not in json.dumps(got["records"])


def test_r674_a_core_without_plan_mode_is_not_used(tmp_path, monkeypatch):
    old = tmp_path / "old-aurora-rs"
    old.write_text(f"#!{sys.executable}\nimport json, sys\nprint(json.dumps({{'ev': 'ready', 'protocol': 'aurora-core/1', 'tools': []}}), flush=True)\n"
                   "sys.stdin.read()\n")
    old.chmod(old.stat().st_mode | stat.S_IXUSR)
    with pytest.raises(RuntimeError, match="older than this Aurora"):
        rustcore.Core(str(old), str(tmp_path / "config.yaml"), "m")
