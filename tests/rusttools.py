"""R708: the core's built-in tools, for tests: one call of `aurora-rs --tool-oracle` each."""
import json
import subprocess

from tests.rules import _exe


def run(tool, **args):
    p = subprocess.run([_exe(), "--tool-oracle"], input=json.dumps([{"tool": tool, "args": args}]),
                       capture_output=True, text=True, timeout=120)
    assert p.returncode == 0, p.stderr
    return json.loads(p.stdout)[0]
