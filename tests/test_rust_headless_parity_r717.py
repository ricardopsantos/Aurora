"""R717: `aurora -t` and `aurora-rs -t` agree in exit code, report and refusals."""
import json
import sys

import pytest

from tests.test_rust_compat_r482 import ROOT, _Model, _run, _setup, _sse, _tool_call, _write_call, aurora_rs  # noqa: F401

CASES = {
    "done": ([_sse({"content": "ok"})], ["--yes"], 0),
    "denied": ([_write_call("n.txt", "x"), _sse({"content": "ok"})], [], 1),
    "step cap": ([_tool_call("read_file", {"path": "a"}, f"c{i}") for i in range(3)], ["--yes", "--max-steps", "2"], 1),
    "approved": ([_write_call("n.txt", "x"), _sse({"content": "ok"})], ["--yes"], 0),
    "empty task": ([], [], 2),
}


@pytest.mark.parametrize("name", CASES)
def test_same_exit_code_and_report(aurora_rs, tmp_path, name):  # noqa: F811
    replies, flags, code = CASES[name]
    got = {}
    for who, argv in (("python", [sys.executable, "-m", "aurora"]), ("rust", [aurora_rs])):
        model = _Model(list(replies))
        try:
            home, work, _cfg, env = _setup(tmp_path / who, model.url)
            env["PYTHONPATH"] = str(ROOT)
            p = _run([*argv, "-t", "" if name == "empty task" else "go", "--json", *flags], env, work)
        finally:
            model.close()
        assert p.returncode == code, (who, p.stdout, p.stderr)
        if code == 2:
            continue
        r = json.loads(p.stdout)
        got[who] = (set(r), r["ok"], r["exit_code"], r["reply"], r["reasons"], [c["name"] for c in r["tool_calls"]],
                    (work / "n.txt").exists())
    if code != 2:
        assert got["python"] == got["rust"]


@pytest.mark.parametrize("who", ["python", "rust"])
def test_no_escape_code_from_the_model_on_the_terminal(aurora_rs, tmp_path, who):  # noqa: F811
    model = _Model([_tool_call("read_file", {"path": "\x1b]0;evil\x07\x1b[2J"}), _sse({"content": "ok"})])
    try:
        home, work, _cfg, env = _setup(tmp_path, model.url)
        env["PYTHONPATH"] = str(ROOT)
        p = _run([*([aurora_rs] if who == "rust" else [sys.executable, "-m", "aurora"]), "-t", "go", "--yes"], env, work)
    finally:
        model.close()
    assert "\x1b" not in p.stderr and "\x07" not in p.stderr
