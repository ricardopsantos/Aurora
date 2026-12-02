"""R604: with -t, a missing config is a config error (exit 2), never "incomplete" (exit 1)."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _run(tmp_path, *args, config_env=None):
    env = {k: v for k, v in os.environ.items() if k != "AURORA_CONFIG"}
    env["AURORA_HOME"] = str(tmp_path / "home")
    if config_env is not None:
        env["AURORA_CONFIG"] = config_env
    return subprocess.run([sys.executable, "-m", "aurora", *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("flag", ["-t", "--task"])
def test_aurora_config_pointing_at_nothing_exits_2(tmp_path, flag):
    r = _run(tmp_path, flag, "hi", config_env=str(tmp_path / "missing.yaml"))
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "AURORA_CONFIG is not a file" in r.stderr
    assert r.stdout == ""


def test_a_config_argument_that_is_not_a_file_exits_2(tmp_path):
    r = _run(tmp_path, "-t", "hi", str(tmp_path / "nope.yaml"))
    assert r.returncode == 2, (r.returncode, r.stderr)
    assert "not a config file" in r.stderr and "aurora --help" in r.stderr
