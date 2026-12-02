"""R585 (R311) on the Rust core: `aurora-rs -t` gets MCP tools as Python's `aurora -t` does. MCP is Python's bundled
extension (`mcp_extension.py`), which the Rust core runs in the aurora-ext/1 host (R477, R495), so a configured
`mcp_servers:` entry gives the model the same `mcp_<server>_<tool>` tools, and a call returns the same result."""
import json
import sys

from tests.test_rust_compat_r482 import ROOT, _Model, _records, _run, _setup, _sse, _tool_call, aurora_rs  # noqa: F401

FAKE = ROOT / "tests" / "fixtures" / "fake_mcp_server.py"


def test_mcp_tools_are_the_same_on_both_cores(aurora_rs, tmp_path):
    got = {}
    for core, argv in (("python", [sys.executable, "-m", "aurora"]), ("rust", [aurora_rs])):
        model = _Model([_tool_call("mcp_fake_echo", {"text": "hello mcp"}, "c1"), _sse({"content": "done"})])
        try:
            home, work, cfg, env = _setup(tmp_path / core, model.url)
            cfg.write_text(cfg.read_text(encoding="utf-8") + "mcp_servers:\n  - name: fake\n    command: "
                           + json.dumps(sys.executable) + "\n    args: [" + json.dumps(str(FAKE)) + "]\n", encoding="utf-8")
            env.update(PYTHONPATH=str(ROOT), AURORA_PYTHON=sys.executable)
            p = _run(argv + ["-t", "go", "--yes"], env, work)
        finally:
            model.close()
        assert p.returncode == 0, (core, p.stderr[-800:])
        names = [t["function"]["name"] for t in model.requests[0].get("tools", [])]
        _sid, recs, _ = _records(home)
        got[core] = ([n for n in names if n.startswith("mcp_")],
                     [(r.get("name"), r.get("output")) for r in recs if r.get("event") == "tool"])
    assert "mcp_fake_echo" in got["python"][0]
    assert got["rust"] == got["python"]
    assert "hello mcp" in got["rust"][1][0][1]
