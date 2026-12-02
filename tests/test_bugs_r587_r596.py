"""R587–R596: ten bugs found in the 2026-11-27 deep dive, one test group each."""
from tests import pypatch as patch


# R587: a hunk that only removes lines (no context) used to leave a blank line
def test_removing_lines_without_context_leaves_no_blank_line():
    h = patch.parse("@@ -2 +1,0 @@\n-b\n")
    assert patch.apply("a\nb\nc\n", h) == "a\nc\n"
    assert patch.apply("a\nb", h) == "a"
    h = patch.parse("@@ -1,2 +0,0 @@\n-a\n-b\n")
    assert patch.apply("a\nb\nc\n", h) == "c\n"


def test_replacing_a_line_with_a_blank_line_still_keeps_it():
    h = patch.parse("@@ -2 +2 @@\n-b\n+\n")
    assert patch.apply("a\nb\nc\n", h) == "a\n\nc\n"


# R588: a short password inside a URL had no shape and too little entropy
def test_a_url_password_is_redacted_but_the_host_stays():
    from aurora import secrets
    t = "DATABASE_URL is postgres://admin:S3cretPw@db:5432/app and http://example.com:8080/x"
    m = secrets.scan(t)
    assert [x.kind for x in m] == ["URL credential"]
    assert secrets.redact(t, m) == ("DATABASE_URL is postgres://<secret>@db:5432/app"
                                    " and http://example.com:8080/x")
    assert secrets.scan("git@github.com:me/repo.git https://github.com/me/repo") == []


# R589: a tool output holding ``` closed the export's fixed ``` fence early
def test_export_fence_outlasts_backticks_in_the_body():
    from aurora import session
    out = session.fence("# README\n```bash\nmake\n```\nafter")
    assert out.startswith("````\n") and out.endswith("\n````")
    assert session.fence("plain").startswith("```\n")
    call = session.format_tool_call("run_command", {"command": "printf '```'"})
    assert call == "→ run_command\n````\nprintf '```'\n````"


# R590: ssh options with values counted as a remote command
def test_ssh_with_option_values_is_still_an_interactive_login():
    from aurora import bashmode
    for cmd in ("ssh -p 2222 host", "ssh -i ~/.ssh/k host", "ssh -p2222 host",
                "ssh -vi key host", "ssh -o StrictHostKeyChecking=no host", "ssh host"):
        assert bashmode.needs_terminal(cmd), cmd
    for cmd in ("ssh -p 2222 host uptime", "ssh host ls -la", "ssh -t host -- top", "ssh -V"):
        assert bashmode.needs_terminal(cmd) is None, cmd


# R591: a wrapper option's value was taken for the program
def test_wrapper_option_values_are_skipped():
    from aurora import bashmode
    for cmd in ("sudo -u postgres psql", "nice -n 10 htop", "env -u FOO vim x",
                "sudo -E vim /etc/hosts", "sudo vim", "FOO=1 sudo -u me top"):
        assert bashmode.needs_terminal(cmd), cmd
    for cmd in ("sudo -u postgres psql -c 'select 1'", "nice -n 10 make", "sudo ls"):
        assert bashmode.needs_terminal(cmd) is None, cmd


# R592: a fenced or quoted draft was committed with its fence/quotes
def test_commit_draft_loses_its_fence_and_quotes():
    from aurora import gitcommit as g
    assert g.clean_message("```\nFix the parser\n\nIt dropped a line\n```") == "Fix the parser\n\nIt dropped a line"
    assert g.clean_message("```text\nFix it\n```") == "Fix it"
    assert g.clean_message('"Fix the parser"') == "Fix the parser"
    assert g.clean_message('Use "x" not "y"') == 'Use "x" not "y"'
    assert g.clean_message("Fix `a` and `b`") == "Fix `a` and `b`"


# R593: the user's git config shaped the diff the model was given
def test_staged_diff_is_plain_whatever_the_git_config(tmp_path):
    import subprocess
    from aurora import gitcommit as g
    run = lambda *a: subprocess.run(["git", *a], cwd=tmp_path, check=True, capture_output=True)
    run("init", "-q")
    run("config", "color.ui", "always")
    run("config", "diff.external", "false")
    (tmp_path / "f").write_text("a\n")
    run("add", "f")
    d = g.staged_diff(str(tmp_path))
    assert d.startswith("diff --git a/f b/f") and "\x1b[" not in d and "+a" in d


# R594: config backups were written with the umask's mode, readable by everyone
def test_config_backups_are_owner_only(tmp_path):
    import os
    from aurora import configedit
    cfg = tmp_path / "config.yaml"
    cfg.write_text("k: v\n")
    os.chmod(cfg, 0o600)
    old = os.umask(0o002)
    try:
        name = configedit.backup_and_write(cfg, "k: w\n", lambda p, t: p.write_text(t))
    finally:
        os.umask(old)
    assert (tmp_path / name).read_text() == "k: v\n"
    assert os.stat(tmp_path / name).st_mode & 0o777 == 0o600


# R595: a symlink loop under a doc-skill root made discovery hang
def test_doc_skill_discovery_survives_symlink_loops(tmp_path):
    import os
    import time
    from aurora import skills
    (tmp_path / "meta" / "plan").mkdir(parents=True)
    (tmp_path / "writing").mkdir()
    (tmp_path / "meta" / "plan" / "SKILL.md").write_text("---\nname: plan\ndescription: x\n---\nbody")
    os.symlink("..", tmp_path / "meta" / "up")
    os.symlink("../meta", tmp_path / "writing" / "top")
    os.symlink(tmp_path / "meta", tmp_path / "linked")          # a real shared category link still counts
    t = time.monotonic()
    found = skills.discover_docs([str(tmp_path)])
    assert time.monotonic() - t < 5
    assert list(found) == ["plan"]


# R596: a `---` inside a frontmatter value ended the block there
def test_frontmatter_ends_at_a_whole_fence_line():
    from aurora import skills
    meta, body = skills._parse_frontmatter("---\nname: x\ndescription: fast --- and safe\n---\nBody\n")
    assert meta["description"] == "fast --- and safe" and body == "Body\n"
    assert skills._parse_frontmatter("---\r\nname: y\r\n---\r\nB") == ({"name": "y"}, "B")
    assert skills._parse_frontmatter("----\nnot: meta\n")[0] == {}
