"""R658: third deep review: tui.py, ui.py, engine.py, agent.py, mcp.py."""
from aurora import tools
from tests import pytools
import sys
import threading
import time
from pathlib import Path

import pytest

from aurora import agent, mcp, skills, tui, ui
from aurora.engine import Engine
from aurora.providers.base import MalformedToolCall, ProviderError
from tests import loop
from tests.test_tui import t  # noqa: F401  (fixture)

REPO = Path(__file__).resolve().parent.parent
HEAD = r'''
import json, os, sys, time, subprocess
from tests import loop
def out(o):
    sys.stdout.write(json.dumps(o) + "\n"); sys.stdout.flush()
def rd():
    l = sys.stdin.readline()
    if not l: sys.exit(0)
    return json.loads(l)
def hello():
    m = rd(); out({"jsonrpc": "2.0", "id": m["id"], "result": {"protocolVersion": "2024-11-05"}}); rd()
    m = rd(); out({"jsonrpc": "2.0", "id": m["id"], "result": {"tools": [{"name": "x"}]}})
hello()
'''


def server(body, **kw):
    return mcp.MCPServer("s", sys.executable, ["-c", HEAD + body], **kw)


def engine(tmp_path, monkeypatch, runtime="", models="models:\n  - {provider: p, model: m}\n"):
    monkeypatch.setenv("AURORA_HOME", str(tmp_path / "home"))
    c = tmp_path / "config.yaml"
    c.write_text("providers:\n  p: {type: openai, base_url: 'http://127.0.0.1:9/v1', api_key: k}\n"
                 "  q: {type: openai, base_url: 'http://127.0.0.1:9/v1', api_key: k}\n" + models + runtime)
    return Engine(str(c))


def test_mcp_non_objects_server_requests_and_odd_results():
    s = server('m = rd(); print(42); print("[1]"); out({"jsonrpc":"2.0","id":m["id"],"method":"ping"})\n'
               'p = rd(); assert p["result"] == {} and "method" not in p\n'
               'out({"jsonrpc":"2.0","id":m["id"],"result":{"content":[3,{"type":"text","text":None},{"type":"text","text":"ok"}]}})\n'
               'm = rd(); out({"jsonrpc":"2.0","id":m["id"],"result":None})\n'
               'm = rd(); out({"jsonrpc":"2.0","id":m["id"],"result":{"content":"nope"}}); rd()\n')
    assert s.call_tool("x", {}).strip() == "ok"
    assert s.call_tool("x", {}) == "" and s.call_tool("x", {}) == ""
    s.close()


def test_mcp_a_server_that_stops_reading_times_out():
    s = server("time.sleep(60)\n", timeout=1)
    start = time.monotonic()
    with pytest.raises(mcp.MCPServerError, match="not reading"):
        s.call_tool("x", {"a": "y" * 2_000_000})
    assert time.monotonic() - start < 10 and s._proc.poll() is not None


def test_mcp_write_and_reply_larger_than_the_pipes_do_not_deadlock():
    s = server('sys.stdout.write(json.dumps({"method":"notifications/x","params":"z"*2000000})+"\\n"); sys.stdout.flush()\n'
               'm = rd(); out({"jsonrpc":"2.0","id":m["id"],"result":{"content":[{"type":"text","text":str(len(m["params"]["arguments"]["a"]))}]}}); rd()\n',
               timeout=5)
    assert s.call_tool("x", {"a": "y" * 1_000_000}) == "1000000"
    s.close()


def test_mcp_cancel_reaches_a_running_call(monkeypatch):
    s = server("rd(); time.sleep(60)\n", timeout=30)
    stop = threading.Event()
    monkeypatch.setitem(pytools.tools._EXTENSION_RUNNERS, "mcp_s_x", mcp._make_runner(s, "x"))
    threading.Timer(0.3, stop.set).start()
    start = time.monotonic()
    assert "cancelled by user" in pytools.run_tool("mcp_s_x", {}, cancel=stop.is_set)
    assert time.monotonic() - start < 5 and s._proc.poll() is None
    s.close()


def test_mcp_closing_stdout_is_restarted_by_the_next_call():
    s = server('m = rd(); os.close(1); time.sleep(60)\n')
    first = s._proc.pid
    with pytest.raises(mcp.MCPServerError, match="closed"):
        s.call_tool("x", {})
    with pytest.raises(mcp.MCPServerError):
        s.call_tool("x", {})
    assert s._proc.pid != first
    s.close()


def test_mcp_teardown_reaches_the_process_group(tmp_path):
    f = tmp_path / "pid"
    s = server(f'p = subprocess.Popen(["sleep", "60"]); open({str(f)!r}, "w").write(str(p.pid))\nrd()\n')
    for _ in range(100):
        if f.exists() and f.read_text():
            break
        time.sleep(0.05)
    pid = int(f.read_text())
    s.close()

    def gone():
        try:
            return open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] == "Z"
        except OSError:
            return True
    if not Path("/proc").is_dir():
        pytest.skip("no /proc")
    assert any(gone() or time.sleep(0.05) for _ in range(60))


def test_mcp_one_bad_entry_costs_only_itself():
    good = {"name": "g", "command": sys.executable, "args": ["-c", HEAD + "rd()"]}
    m = mcp.MCPManager(["x", 3, {"name": "a", "command": 5}, {"name": "b", "command": "c", "args": 7},
                        {"name": "c", "command": "c", "env": {"A": 1}}, good])
    assert [s["name"] for s in m.specs()] == ["mcp_g_x"] and len(m.errors) == 5
    m.close_all()
    assert mcp.MCPManager({"a": 1}).errors


class Fake:
    base_url, api_key = "", "k"

    def __init__(self, *steps):
        self.steps = list(steps)

    def turn(self, *a, **k):
        raise self.steps.pop(0)


def test_a_provider_error_in_the_corrective_retry_ends_the_turn_cleanly():
    said = []
    cb = agent.AgentCallbacks(
        on_text=lambda c: None, on_tool_start=lambda *a: None, on_tool_result=lambda *a: None,
        approve=lambda *a: ("n", ""), ask_continue=lambda n: (False, ""), notify=said.append, cancelled=lambda: False)
    msgs = [{"role": "user", "content": "hi"}]
    turn = loop.run_turn(Fake(MalformedToolCall("bad"), ProviderError("down")), "m", msgs, "", cb, 5, True)
    assert msgs == [{"role": "user", "content": "hi"}] and "down" in turn.events[-1]["error"]


@pytest.mark.parametrize("line", ["max_iterations: lots", "timeout: soon", "timeout: .nan", "daily_budget_usd: five",
                                  "secret_allowlist: ", "secret_allowlist: 7", "max_iterations: 0"])
def test_a_bad_runtime_number_never_stops_the_start(tmp_path, monkeypatch, line):
    e = engine(tmp_path, monkeypatch, f"runtime:\n  {line}\n")
    assert e.max_iterations == 5 and e.timeout == 300 and e.daily_budget == 0
    assert "secret" in line or any(line.split(":")[0] in w for w in e.extension_warnings)


def test_fallback_knows_models_by_provider_too(tmp_path, monkeypatch):
    e = engine(tmp_path, monkeypatch, models="models:\n  - {provider: p, model: local}\n  - {provider: q, model: local, tools: false}\n")
    assert [m["provider"] for m in e._fallback_models()] == ["q"]
    e.model_fallback, e.turn_overrides, seen = True, {"temperature": 1}, []
    e._loop = lambda prov, model, cb, te, fe: (seen.append((te, dict(prov.extra_body))), (_ for _ in ()).throw(ProviderError("x")))[1]
    fe = type("F", (), {"notify": lambda *a: None})()
    with pytest.raises(ProviderError):
        e._run_turn_with_fallback(e._provider_for(e.current), "local", None, True, fe)
    assert seen[1] == (False, {"temperature": 1})


def test_an_unknown_provider_is_said_not_raised(tmp_path, monkeypatch):
    e = engine(tmp_path, monkeypatch, models="models:\n  - {model: m}\n")
    said = []
    e.send("hi", type("F", (), {"notify": lambda s, m: said.append(m)})())
    assert "not in config.yaml" in said[-1] and e.messages == []


def test_resume_keeps_what_clear_dropped_dropped(tmp_path, monkeypatch):
    e = engine(tmp_path, monkeypatch)
    for ev, text in (("user", "secret plan"), ("assistant", "ok"), ("clear", None), ("user", "new"), ("assistant", "yes")):
        e.session.log(ev, **({"text": text} if text else {"forget": True}))
    sid = e.session.id
    assert e.resume_from(sid) == 1
    assert [m["content"] for m in e.messages] == ["new", "yes"]
    e.session.log("clear", forget=True)
    assert e.resume_from(sid) == 0 and e.messages == [] and e.session.id == sid


def test_try_never_runs_beside_a_turn():
    assert not ui.side_safe_command("/try fix it") and ui.side_safe_command("/try help")


def test_odd_digits_are_not_numbers(monkeypatch):
    answers = iter(["²", "1"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    assert ui.select("?", [("y", "Yes")]) == "y"


def test_a_skill_with_capitals_runs(monkeypatch, capsys):
    monkeypatch.setattr(skills, "discover", lambda *_: {"MySkill": Path("x")})
    monkeypatch.setattr(skills, "run", lambda name, arg, base: f"ran {name} {arg}")
    ui._handle_command(type("E", (), {"cfg": {}})(), None, "/MySkill a")
    assert "ran MySkill a" in capsys.readouterr().out


@pytest.mark.parametrize("cmd", ["cd x & y", "cd x > f", "cd x\nls", "cd x < f"])
def test_only_a_plain_cd_is_taken_by_aurora(cmd):
    assert tui.Tui._bash_cd_target(cmd) is None


def test_a_failed_startup_leaves_a_working_worker(t, monkeypatch):
    monkeypatch.setattr(t, "_banner", lambda: 1 / 0)
    ran = []
    monkeypatch.setattr(ui, "_handle_command", lambda e, f, line: ran.append(line) or False)
    monkeypatch.setattr(t.app, "exit", lambda: None)
    t._inbox.put("/quit")
    th = threading.Thread(target=t._worker, daemon=True)
    th.start()
    th.join(10)
    assert ran == ["/quit"] and not t._busy


def test_r658_a_clear_that_only_leaves_a_chat_does_not_empty_it(tmp_path, monkeypatch):
    e = engine(tmp_path, monkeypatch)
    for ev in ("user", "assistant"):
        e.session.log(ev, text=ev + " said")
    old = e.session.id
    e.reset(forget=False)          # the web's New Chat
    e.session.log("clear")         # and a record written before `forget` existed
    e.session.log("reset")
    assert e.resume_from(old) == 1 and [m["content"] for m in e.messages] == ["user said", "assistant said"]
    e.reset()                      # /reset really drops it
    assert e.resume_from(old) == 0 and e.messages == []
