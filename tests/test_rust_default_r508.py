"""R508/R700: turns run on the Rust core; without it they fail with the install hint."""

import pytest

from aurora import rustcore
from tests.test_core import FakeProvider, _FEQuiet, _mk_engine
from tests.test_rust_compat_r482 import aurora_rs  # noqa: F401
from aurora.providers.base import TurnResult

REAL = rustcore.run_turn


class _FE(_FEQuiet):
    def __init__(self):
        self.notes = []

    def notify(self, m):
        self.notes.append(m)


@pytest.fixture
def eng(tmp_path, monkeypatch, aurora_rs):
    monkeypatch.setenv("AURORA_RS", aurora_rs)
    e = _mk_engine(tmp_path, monkeypatch)
    e.redact_secrets = False
    monkeypatch.setattr(e, "_provider_for", lambda *a, **k: FakeProvider([TurnResult(text="hi", stop_reason="end")]))
    yield e
    if getattr(e, "_rust_core", None):
        e._rust_core.close()


def test_a_turn_runs_on_the_rust_core_whatever_the_config_says(eng, monkeypatch):
    eng.runtime["core"] = "python"                      # R700: there is no other loop
    monkeypatch.setenv("AURORA_CORE", "python")
    eng.send("q", _FE())
    assert eng._rust_core is not None


def test_without_the_core_a_turn_fails_with_the_install_hint(eng, monkeypatch, tmp_path):
    monkeypatch.setenv("AURORA_RS", str(tmp_path / "nope"))
    with pytest.raises(rustcore.CoreUnavailable, match="install.sh"):
        eng.send("q", _FE())
    assert eng.messages == []                           # nothing ran, the prompt is not left dangling


def test_without_a_config_file_the_core_says_so(eng):
    eng.config_path = None
    with pytest.raises(rustcore.CoreUnavailable, match="no config file"):
        REAL(eng, None, "m", None, True)


def test_the_retired_setting_is_named_in_the_core_line(eng, monkeypatch):
    monkeypatch.delenv("AURORA_CORE", raising=False)
    eng.runtime["core"] = "python"
    text, warn = rustcore.describe(eng)
    assert warn and "runtime.core: python" in text and "no Python loop any more" in text
    del eng.runtime["core"]
    monkeypatch.setenv("AURORA_CORE", "python")
    assert "AURORA_CORE=python" in rustcore.describe(eng)[0]
    monkeypatch.delenv("AURORA_CORE")
    assert "Python" not in rustcore.describe(eng)[0]


def test_headless_without_the_core_is_one_line_and_exit_1(eng, monkeypatch, tmp_path, capsys):
    from aurora import headless
    monkeypatch.setenv("AURORA_RS", str(tmp_path / "nope"))
    assert headless.run(eng, "q") == 1
    assert "incomplete — aurora-rs not found" in capsys.readouterr().err
