"""R699: classic terminal UI: what is shown before a yes, and typed text kept as typed."""
from types import SimpleNamespace

import pytest

from aurora import bootstrap, ui

HIDE = "ok \x1b[8m hidden \x1b[0m"


@pytest.fixture
def answers(monkeypatch):
    monkeypatch.setattr(ui, "confirm", lambda *a, **k: False)


def test_the_whole_project_prompt_is_shown_before_trust(monkeypatch, capsys, answers):
    text = "a" * 5000 + " LAST WORDS " + HIDE
    monkeypatch.setattr(bootstrap, "load", lambda *_: (text, "project (x)"))
    monkeypatch.setattr(bootstrap, "needs_trust", lambda *_: True)
    ui._run_bootstrap(SimpleNamespace(), None)
    out = capsys.readouterr().out
    assert "LAST WORDS" in out and "\x1b[8m" not in out


def test_the_whole_download_is_shown_before_saving(monkeypatch, capsys, answers):
    monkeypatch.setattr(bootstrap, "fetch_url", lambda *_: "a" * 3000 + " LAST WORDS " + HIDE)
    ui._bootstrap_cmd(SimpleNamespace(), None, "set https://example.com/p.md")
    out = capsys.readouterr().out
    assert "LAST WORDS" in out and "\x1b[8m" not in out


def test_a_gated_extension_tool_shows_its_arguments(monkeypatch, capsys):
    monkeypatch.setattr(ui, "select", lambda *a, **k: "n")
    ui.TerminalFrontend().approve("deploy_site", {"target": "production", "path": "/srv"}, "")
    out = capsys.readouterr().out
    assert "production" in out and "/srv" in out


@pytest.mark.parametrize("typed,sent", [(r"!printf 'a\nb'", r"printf 'a\nb'"), ("!ls", "ls")])
def test_a_shell_line_keeps_its_backslashes(typed, sent):
    assert ui._typed_line(typed) == "!" + sent


def test_prose_still_expands():
    assert ui._typed_line(r"a\nb") == "a\nb"


def test_a_menu_key_keeps_its_case(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "YES")
    assert ui.select("q", [("Yes", "Yes")]) == "Yes"
