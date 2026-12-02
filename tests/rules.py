"""R704: the standing approval rules as the Rust core applies them, for the tests that check them. Same calls as the
Python matcher had; each asks `aurora-rs --policy-oracle`."""
import functools
import json
import subprocess
from pathlib import Path

import pytest

from aurora import approve

ROOT = Path(__file__).resolve().parent.parent
CARGO = Path.home() / ".cargo" / "bin" / "cargo"


@functools.cache
def _exe():
    if not CARGO.is_file():
        pytest.skip("cargo not installed")
    subprocess.run([str(CARGO), "build", "-q", "-p", "aurora-cli"], cwd=ROOT, check=True, timeout=900)
    return str(ROOT / "target" / "debug" / "aurora-rs")


def _ask(case):
    p = subprocess.run([_exe(), "--policy-oracle"], input=json.dumps([case]), capture_output=True, text=True, timeout=60)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)[0]


def is_allowed(tool, args, data=None):
    if data is not None:
        return _ask({"tool": tool, "args": args, "allow": data, "deny": {}, "session": approve.session_rules()})["allowed"]
    return _ask({"op": "allowed", "tool": tool, "args": args, "session": approve.session_rules()})


def is_denied(tool, args, data=None):
    if data is not None:
        return _ask({"tool": tool, "args": args, "allow": {}, "deny": data})["denied"]
    return _ask({"op": "denied", "tool": tool, "args": args})


def add_rule(tool, args):
    return _ask({"op": "add_allow", "tool": tool, "args": args})


def add_deny_rule(tool, args):
    return _ask({"op": "add_deny", "tool": tool, "args": args})


def add_session_rule(tool, args):
    rule = _ask({"op": "add_session", "tool": tool, "args": args})
    if rule and rule not in approve._SESSION_RULES.setdefault(tool, []):
        approve._SESSION_RULES[tool].append(rule)
    return rule
