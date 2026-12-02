"""R635: two providers with a model of the same id: the turn runs on the picked one, on both cores."""
import sys

import pytest
import yaml

from tests.test_rust_compat_r482 import _Model, _run, _setup, _sse, aurora_rs  # noqa: F401


@pytest.mark.parametrize("picked", ["one", "two"])
@pytest.mark.parametrize("core", ["rust", "python", "direct", "flag"])
def test_the_picked_provider_gets_the_turn(aurora_rs, tmp_path, core, picked):  # noqa: F811
    models = {n: _Model([_sse({"content": "from " + n})]) for n in ("one", "two")}
    try:
        home, work, cfg, env = _setup(tmp_path, models["one"].url)
        c = yaml.safe_load(cfg.read_text())
        base = next(iter(c["providers"].values()))
        c["providers"] = {n: {**base, "base_url": m.url} for n, m in models.items()}
        c["models"] = [{"provider": n, "model": "local", "tools": True} for n in models]
        c.setdefault("runtime", {})["core"] = "python" if core == "python" else "rust"
        cfg.write_text(yaml.safe_dump(c))
        other = {"one": "two", "two": "one"}[picked]
        last = other if core == "flag" else picked
        (home / "state.yaml").write_text(yaml.safe_dump({"last_model": "local", "last_provider": last}))
        env["AURORA_RS"] = aurora_rs
        cmd = [sys.executable, "-m", "aurora"] if core in ("rust", "python") else [aurora_rs, "--config", str(cfg)]
        if core == "flag":
            cmd += ["--model", "local", "--provider", picked]
        p = _run([*cmd, "-t", "hello"], env, work)
        assert p.returncode == 0 and "from " + picked in p.stdout, p.stdout + p.stderr
        assert models[picked].requests and not models[other].requests
    finally:
        for m in models.values():
            m.close()


def test_an_unknown_pair_is_refused(aurora_rs, tmp_path):  # noqa: F811
    model = _Model([_sse({"content": "wrong"})])
    try:
        _home, work, cfg, env = _setup(tmp_path, model.url)
        name = yaml.safe_load(cfg.read_text())["models"][0]["model"]
        p = _run([aurora_rs, "--config", str(cfg), "--model", name, "--provider", "nope", "-t", "hi"], env, work)
        assert p.returncode != 0 and not model.requests
    finally:
        model.close()
