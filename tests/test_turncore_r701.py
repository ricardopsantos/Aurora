"""R701: the core is behind an interface: a turn runs on any object that has it, with every front end unchanged."""
import pytest

from aurora import agent, headless, service, turncore, ui
from tests.test_core import _FEQuiet, _mk_engine


class _OtherCore:
    def run_turn(self, engine, provider, model, cb, tools_enabled):
        engine.messages.append({"role": "assistant", "content": "from another core"})
        cb.on_text("from another core")
        return agent.Turn()

    def compact(self, engine, provider, model, limit, keep_recent_tokens, require_summary, notify, cancel):
        return {"folded": 0, "summarized": False, "failure": None, "used": 0}

    def scan_secrets(self, text):
        return []

    def describe(self, engine):
        return "other core", False

    def program(self):
        return "", "none"


@pytest.fixture
def eng(tmp_path, monkeypatch):
    monkeypatch.setenv("AURORA_RS", str(tmp_path / "nope"))      # no Rust core anywhere
    e = _mk_engine(tmp_path, monkeypatch)
    e.redact_secrets = False
    turncore.use(_OtherCore())
    yield e
    turncore.use(None)


def test_a_turn_runs_on_another_core(eng):
    eng.send("hi", _FEQuiet())
    assert eng.messages[-1]["content"] == "from another core"
    assert getattr(eng, "_rust_core", None) is None


def test_the_front_ends_need_no_change(eng, capsys):
    assert "other core" in ui.core_line(eng)
    assert service.core_program() == ("", "none")
    assert headless.run(eng, "hi") == 0
    assert "from another core" in capsys.readouterr().out


def test_the_default_is_the_rust_core():
    from aurora import rustcore
    assert turncore.active() is rustcore
    assert isinstance(rustcore, turncore.TurnCore) and isinstance(_OtherCore(), turncore.TurnCore)


def test_the_web_health_reports_whatever_core_there_is(eng, monkeypatch):
    from aurora.web import server
    monkeypatch.setattr(server, "_drift_cache", (0.0, {}))
    d = server.code_drift()
    assert (d["core"], d["core_build"]) == ("", "none")
