"""R585 (R91/R337) on the Rust core: `aurora-rs -t --json` prices a run as Python's headless mode does (billed prompt
tokens of every request plus output, from the shipped catalog), and reports null for an unpriced model."""
import json
import sys

import pytest

from tests.test_rust_compat_r482 import _Model, _run, _setup, _sse, _tool_call, aurora_rs  # noqa: F401

_CATALOG = json.loads((__import__("pathlib").Path(__file__).resolve().parent.parent
                       / "aurora" / "providers" / "remote_context_limits.json").read_text(encoding="utf-8"))
PRICED = next(e["model"] for e in _CATALOG
              if isinstance(e.get("price_in_per_mtok"), (int, float)) and isinstance(e.get("price_out_per_mtok"), (int, float)))


def _report(aurora_rs, tmp_path, model_name):
    out = {}
    for core, argv in (("python", [sys.executable, "-m", "aurora"]), ("rust", [aurora_rs])):
        # two requests (a tool call, then the answer), so the billed prompt is the sum, not the last one
        model = _Model([_tool_call("list_dir", {"path": "."}), _sse({"content": "done"}, usage=(1200, 300))])
        try:
            _home, work, cfg, env = _setup(tmp_path / core, model.url)
            cfg.write_text(cfg.read_text(encoding="utf-8").replace("model: local", f"model: {json.dumps(model_name)}"),
                           encoding="utf-8")
            p = _run(argv + ["-t", "go", "--yes", "--json"], env, work)
        finally:
            model.close()
        assert p.returncode == 0, (core, p.stderr[-800:])
        out[core] = json.loads(p.stdout)
    return out


def test_a_priced_model_costs_the_same_on_both_cores(aurora_rs, tmp_path):
    got = _report(aurora_rs, tmp_path, PRICED)
    assert got["python"]["cost_usd"] is not None and got["python"]["cost_usd"] > 0
    assert got["rust"]["cost_usd"] == pytest.approx(got["python"]["cost_usd"], abs=1e-6)


def test_an_unpriced_model_reports_null_on_both_cores(aurora_rs, tmp_path):
    got = _report(aurora_rs, tmp_path, "local")
    assert got["python"]["cost_usd"] is None and got["rust"]["cost_usd"] is None
