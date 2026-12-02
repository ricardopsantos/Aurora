# summary: R606-R608: sandbox "all" by default, one restart of a dead MCP server, and a boxed MCP server on request.
import sys
from pathlib import Path

import pytest

from aurora import mcp, sandbox

_FAKE = str(Path(__file__).parent / "fixtures" / "fake_mcp_server.py")


@pytest.mark.parametrize("runtime,mode", [
    ({}, "all"), ({"sandbox": "nonsense"}, "all"), ({"sandbox": "web"}, "web"),
    ({"sandbox": "off"}, "off"), ({"sandbox": False}, "off")])
def test_r606_mode(runtime, mode):
    assert sandbox.mode_from(runtime) == mode


def test_r607_a_dead_server_is_restarted_once_by_the_next_call():
    server = mcp.MCPServer("fake", sys.executable, [_FAKE])
    try:
        name = server.tools[0]["name"]
        first = server._proc.pid
        server._kill_unresponsive()
        server.call_tool(name, {"text": "hi"})
        assert server._proc.pid != first and server._proc.poll() is None
        server._kill_unresponsive()
        with pytest.raises(mcp.MCPServerError):
            server.call_tool(name, {"text": "hi"})  # the one restart is spent
    finally:
        server.close()


def test_r607_a_closed_server_stays_closed():
    server = mcp.MCPServer("fake", sys.executable, [_FAKE])
    name, pid = server.tools[0]["name"], server._proc.pid
    server.close()
    with pytest.raises(Exception):
        server.call_tool(name, {"text": "hi"})
    assert server._proc.pid == pid


@pytest.mark.parametrize("value", [True, "yes"])
def test_r608_a_server_that_cannot_be_boxed_is_not_started(monkeypatch, value):
    monkeypatch.setattr(sandbox, "check", lambda p: (False, "no tool"))
    manager = mcp.MCPManager([{"name": "fake", "command": sys.executable, "args": [_FAKE], "sandbox": value}])
    assert manager.specs() == [] and "not started" in manager.errors[0]


def test_r608_a_boxed_server_runs_inside_the_box(monkeypatch):
    seen = {}

    def fake_argv(policy, command, workspace, shell, chdir=None):
        seen["command"] = command
        return ["/bin/sh", "-c", command]

    monkeypatch.setattr(sandbox, "check", lambda p: (True, ""))
    monkeypatch.setattr(sandbox, "argv", fake_argv)
    manager = mcp.MCPManager([{"name": "fake", "command": sys.executable, "args": [_FAKE], "sandbox": True}])
    try:
        assert manager.specs() and _FAKE in seen["command"]
    finally:
        manager.close_all()


def test_r608_real_box(tmp_path, monkeypatch):
    policy = sandbox.policy_from({}, str(tmp_path / "home"))
    if not sandbox.check(policy)[0]:
        pytest.skip("no working sandbox here")
    monkeypatch.chdir(Path(__file__).resolve().parent.parent)  # the repo holds the fake server
    server = mcp.MCPServer("fake", sys.executable, [_FAKE], box=policy)
    try:
        assert server.tools
    finally:
        server.close()
