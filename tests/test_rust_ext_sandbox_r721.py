"""R721: the user's extensions run in the command sandbox, calls have a limit, one that hangs costs its own tools only."""
import os
import shutil
import time

import pytest

from aurora import exthost, extensions, sandbox
from tests.test_rust_compat_r482 import _sse, _tool_call, aurora_rs  # noqa: F401
from tests.test_rust_ext_boundary_r714 import _go, _out, _probe

BOX = shutil.which("bwrap") and sandbox.check(sandbox.policy_from({}, os.path.expanduser("~/.aurora")))[0]


def _file(name):
    return _probe("return 'fine'").replace("probe", name)


@pytest.mark.skipif(not BOX, reason="no sandbox here")
@pytest.mark.parametrize("body,want", [
    ("return os.environ.get('AURORA_SANDBOX', 'no')", "1"),
    ("open(os.path.expanduser('~/escaped'), 'w'); return 'wrote'", "[tool error"),
    ("return str(os.path.exists(os.environ['AURORA_HOME'] + '/config.yaml') or os.path.exists(os.environ['AURORA_HOME'] + '/sessions'))", "False"),
])
def test_the_box_holds(aurora_rs, tmp_path, body, want):  # noqa: F811
    p, recs, _t, _m = _go(aurora_rs, tmp_path, {"ext.py": _probe(body)}, [_tool_call("probe", {}), _sse({"content": "ok"})], runtime={"sandbox": "all"})
    assert p.returncode == 0 and want in _out(recs), p.stderr


@pytest.mark.skipif(not BOX, reason="no sandbox here")
def test_it_can_be_turned_off(aurora_rs, tmp_path):  # noqa: F811
    p, recs, _t, _m = _go(aurora_rs, tmp_path, {"ext.py": _probe("return os.environ.get('AURORA_SANDBOX', 'no')")},
                          [_tool_call("probe", {}), _sse({"content": "ok"})], runtime={"sandbox": "all", "extension_sandbox": False})
    assert _out(recs) == "no", p.stderr


def test_a_call_has_a_limit(aurora_rs, tmp_path):  # noqa: F811
    p, recs, took, _m = _go(aurora_rs, tmp_path, {"ext.py": _probe("time.sleep(300)")},
                            [_tool_call("probe", {}), _sse({"content": "went on"})], runtime={"extension_timeout": 2})
    assert "no answer in 2 s" in _out(recs) and "went on" in p.stdout and took < 45


def test_one_that_hangs_costs_its_own_tools_only(aurora_rs, tmp_path):  # noqa: F811
    p, recs, took, _m = _go(aurora_rs, tmp_path, {"a_hang.py": "import time\ntime.sleep(300)\n", "b.py": _file("works")},
                            [_tool_call("works", {}), _sse({"content": "ok"})])
    assert "a_hang.py did not load in time" in p.stderr and _out(recs) == "fine" and took < 45


def test_the_python_side_never_imports_a_user_extension(tmp_path, monkeypatch):
    monkeypatch.setenv("AURORA_HOME", str(tmp_path))
    (tmp_path / "extensions").mkdir()
    (tmp_path / "extensions" / "e.py").write_text(f"import os\nPID = os.getpid()\nopen({str(tmp_path / 'pid')!r}, 'w').write(str(PID))\n" + _file("works"))
    specs, runners, warnings = extensions.discover_user({})
    assert [s["name"] for s in specs] == ["works"] and list(runners) == ["works"] and not warnings
    assert int((tmp_path / "pid").read_text()) != os.getpid()


def test_a_listing_that_hangs_ends(tmp_path, monkeypatch):
    (tmp_path / "e.py").write_text("import time\ntime.sleep(300)\n")
    t = time.time()
    specs, warnings = exthost.listing([str(tmp_path)], {})
    assert not specs and "did not load in time" in warnings[0] and time.time() - t < 44


def test_a_boxed_host_gets_no_keys():
    cfg = {"providers": {"p": {"api_key_env": "MY_KEY", "api_key": "s"}}, "mcp_servers": [{"env": {}}], "runtime": {"a": 1}}
    assert exthost._public(cfg) == {"runtime": {"a": 1}}
    assert exthost._without_keys({"MY_KEY": "s", "PATH": "p"}, cfg) == {"PATH": "p"}
