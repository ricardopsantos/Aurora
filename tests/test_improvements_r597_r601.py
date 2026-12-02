"""R597–R601: five improvements to features Aurora already has (2026-11-27)."""
import json

from aurora import session


# R597: /search matches every word, not only the exact phrase
def test_search_matches_every_word_in_any_order(tmp_path, monkeypatch):
    monkeypatch.setenv("AURORA_HOME", str(tmp_path))
    session._SEARCH.clear()
    d = session.sessions_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / "aaa111.jsonl").write_text(
        json.dumps({"event": "tool", "output": "timeout talking to Docker daemon"}) + "\n")
    (d / "bbb222.jsonl").write_text(json.dumps({"event": "user", "text": "docker only"}) + "\n")
    ids = lambda q: [r[0] for r in session.search_sessions(q)]
    assert ids("docker timeout") == ["aaa111"]
    assert sorted(ids("docker")) == ["aaa111", "bbb222"]
    assert ids('"docker timeout"') == []
    assert ids('"talking to docker"') == ["aaa111"]
    assert session.search_terms('  Docker   Timeout ') == ["docker", "timeout"]


# R598: these shapes have names and are caught whole, not by entropy luck
def test_named_key_shapes_are_caught_whole():
    from aurora import secrets
    t = " ".join(["sk-ant-" + "api03-Abc9DefGhiJklMnoPqrStu-x_Y",
                  "github_pat_" + "11ABCDEFG0123456789_abcdefghijklmno",
                  "AIza" + "SyA1234567890abcdefghijklmnopqrstuv",
                  "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0In0.dozjgNryP4J3jVmNHl0w5N"])
    m = secrets.scan(t)
    assert [x.kind for x in m] == ["Anthropic key", "GitHub fine-grained token", "Google API key", "JWT"]
    assert secrets.redact(t, m) == "<secret> <secret> <secret> <secret>"


# R599: /commit edits the summary and the body separately; the body is several lines
def test_commit_summary_and_body_edits():
    from aurora import gitcommit as g
    assert g.with_summary("Old\n\nbody line", "New") == "New\n\nbody line"
    assert g.with_summary("Old", "New") == "New"
    assert g.with_body("Fix it", "why\n\nmore") == "Fix it\n\nwhy\n\nmore"
    assert g.with_body("Fix it\n\nold body", "") == "Fix it"


def test_commit_flow_writes_a_multi_line_body(tmp_path, monkeypatch, capsys):
    import subprocess
    from aurora import ui
    run = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True, text=True)
    run("init", "-q")
    run("config", "user.email", "t@example.com")
    run("config", "user.name", "t")
    (tmp_path / "f").write_text("a\n")
    run("add", "f")
    monkeypatch.chdir(tmp_path)
    choices = iter(["b", "e", "y"])
    lines = iter(["First reason.", "", "Second paragraph.", ".", "Add f"])
    monkeypatch.setattr(ui, "select", lambda *a, **k: next(choices))
    monkeypatch.setattr("builtins.input", lambda *a: next(lines))
    ui._commit_cmd(None, None, "draft summary")
    assert "committed" in capsys.readouterr().out
    assert run("log", "-1", "--format=%B").stdout.strip() == "Add f\n\nFirst reason.\n\nSecond paragraph."


# R600: /budget in the terminal takes the web page's range and accepts "$5"
def test_terminal_budget_validates_like_the_web(capsys):
    from aurora import ui

    class Eng:
        session_budget = daily_budget = 0.0
        _cost = 0.0
        set_session_budget = lambda self, v: setattr(self, "session_budget", v)
        set_daily_budget = lambda self, v: setattr(self, "daily_budget", v)
        spent_today = lambda self: 0.0
    e = Eng()
    for bad in ("nan", "inf", "-5", "20000", "day nan"):
        ui._budget_cmd(e, bad)
        assert "usage" in capsys.readouterr().out, bad
        assert e.session_budget == 0 and e.daily_budget == 0
    ui._budget_cmd(e, "$5")
    ui._budget_cmd(e, "day 2.5")
    assert (e.session_budget, e.daily_budget) == (5.0, 2.5)
    ui._budget_cmd(e, "off")
    assert e.session_budget == 0


# R601: the git-commit editor hint sees through git's global options
def test_git_commit_hint_skips_global_options():
    from aurora import bashmode
    for cmd in ("git -C repo commit", "git -c user.name=x commit -a", "git --no-pager commit", "git commit"):
        assert bashmode.needs_terminal(cmd), cmd
    for cmd in ("git -C repo commit -m x", "git -C repo status", "git -c core.pager=cat log"):
        assert bashmode.needs_terminal(cmd) is None, cmd
