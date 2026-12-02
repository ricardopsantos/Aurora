"""R660: Esc reaches a running extension call (an MCP call) on the Rust core, and the extension tools keep working."""
import io
import json
import os
import sys
import tempfile
import threading
import time

from aurora import exthost

from tests.test_rust_compat_r482 import _Model, _records, _setup, _sse, _tool_call, aurora_rs  # noqa: F401
from tests.test_rust_core_r499 import _FE

EXT = '''
import os, time
def nap(_cancel=None, **_):
    end = time.time() + 40
    while time.time() < end:
        if _cancel and _cancel():
            return f"stopped by itself in {os.getpid()}"
        time.sleep(0.05)
    return "slept"
nap.cancellable = True
def stuck(**_):
    time.sleep(40)
    return "slept"
def pid(**_):
    return str(os.getpid())
SPEC = [{"name": n, "description": n, "parameters": {"type": "object", "properties": {}}} for n in ("nap", "stuck", "pid")]
RUNNERS = {"nap": nap, "stuck": stuck, "pid": pid}
'''


class _Esc(_FE):
    """Presses Esc a moment after a slow tool starts."""

    def __init__(self):
        super().__init__("y")
        self.at = None

    def on_tool_start(self, name, args):
        super().on_tool_start(name, args)
        self.at = time.time() + 0.5 if name in ("nap", "stuck") else None

    def cancelled(self):
        return self.at is not None and time.time() > self.at


def test_r660_esc_stops_an_extension_call_and_the_tools_still_work(aurora_rs, tmp_path, monkeypatch):
    # a cancelled turn asks the model nothing more
    replies = [_tool_call("pid", {}, "c1"), _sse({"content": "ok"}), _tool_call("nap", {}, "c2"),
               _tool_call("pid", {}, "c3"), _sse({"content": "ok"}), _tool_call("stuck", {}, "c4"),
               _tool_call("pid", {}, "c5"), _sse({"content": "ok"})]
    model = _Model(replies)
    try:
        home, work, cfg, env = _setup(tmp_path, model.url)
        cfg.write_text(cfg.read_text() + "  core: rust\n")
        (home / "extensions").mkdir()
        (home / "extensions" / "slow.py").write_text(EXT)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        monkeypatch.setenv("AURORA_RS", aurora_rs)
        monkeypatch.setenv("AURORA_PYTHON", sys.executable)
        monkeypatch.chdir(work)
        from aurora.engine import Engine
        e = Engine(str(cfg))
        fe = _Esc()
        took = []
        for prompt in ("one", "two", "three", "four", "five"):
            fe.at, t = None, time.time()
            e.send(prompt, fe)
            took.append(time.time() - t)
        e._rust_core.close()
    finally:
        model.close()
    out = [(s[1], s[2]) for s in fe.seen if s[0] == "result"]
    pids = [o for n, o in out if n == "pid"]
    naps = [o for n, o in out if n == "nap"]
    stuck = [o for n, o in out if n == "stuck"]
    assert naps == [f"stopped by itself in {pids[0]}"], out          # asked, and the host lived on
    assert pids[1] == pids[0], out
    assert stuck == ["[cancelled by user — the extension host was stopped]"], out
    assert pids[2] != pids[0], out                                   # a new host for the next call
    assert max(took) < 20, took


def test_r660_the_host_takes_a_cancel_while_a_call_runs():
    r, w = os.pipe()
    inp, send = os.fdopen(r, "rb"), os.fdopen(w, "wb", buffering=0)
    out = io.BytesIO()
    d = tempfile.mkdtemp()
    p = os.path.join(d, "slow.py")
    open(p, "w").write(EXT)
    t = threading.Thread(target=exthost.serve, args=(inp, out), daemon=True)
    t.start()
    for m in ({"id": 1, "method": "initialize", "params": {"paths": [p]}},
              {"id": 2, "method": "tools/call", "params": {"name": "nap", "arguments": {"_cancel": "from the model"}}},
              {"method": "cancel", "params": {"id": 2}}, {"id": 3, "method": "shutdown"}):
        send.write(json.dumps({"jsonrpc": "2.0", **m}).encode() + b"\n")
    t.join(10)
    got = [json.loads(x) for x in out.getvalue().splitlines()]
    assert not t.is_alive() and [g["id"] for g in got] == [1, 2, 3]
    assert got[1]["result"]["output"].startswith("stopped by itself")
