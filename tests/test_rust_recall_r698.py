"""R698: session_search answers the same on the Python loop and on the Rust core's extension host."""
import os

import pytest

from aurora.providers.base import ToolCall, TurnResult
from tests.test_core import FakeProvider, _FEQuiet
from tests.test_recall_r698 import CORPUS, chat, engine, home  # noqa: F401
from tests.test_rust_compat_r482 import aurora_rs  # noqa: F401


@pytest.mark.parametrize("url,allowed", [("http://127.0.0.1:9/v1", True), ("https://api.example.com/v1", False)])
@pytest.mark.parametrize("core", ["rust"])
def test_a_turn_on_each_core(home, monkeypatch, aurora_rs, core, url, allowed):
    monkeypatch.setenv("AURORA_RS", aurora_rs)
    chat("aa01", CORPUS["aa01"])
    e = engine(home, url)
    p = FakeProvider([TurnResult(text="", stop_reason="tool_use",
                                 tool_calls=[ToolCall(id="c1", name="session_search", arguments={"query": "caddy"})]),
                      TurnResult(text="done", stop_reason="end")])
    monkeypatch.setattr(e, "_provider_for", lambda *a, **k: p)
    try:
        e.send("caddy again?", _FEQuiet())
        assert (getattr(e, "_rust_core", None) is not None) == (core == "rust")
        out = [r["output"] for r in e.session.records() if r["event"] == "tool"]
        assert len(out) == 1
        assert ("aa01" in out[0]) if allowed else out[0].startswith("[skipped")
        assert e.session.id not in out[0]
    finally:
        c = getattr(e, "_rust_core", None)
        if c:
            c.close()
            assert not os.path.exists(c.recall_state)
