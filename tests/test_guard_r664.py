"""R664: secret file names are matched without case; Esc during a checkpoint runs nothing."""
from tests import pyguard
from pathlib import Path

import pytest

from aurora import guard
from tests import loop


@pytest.mark.parametrize("p", ["/home/u/.SSH/id_rsa", "/home/u/.Netrc", "/etc/Shadow", "/private/etc/Sudoers",
                               "/home/u/.Aws/credentials", "/x/KEYS.ENC", "/x/A.PEM"])
def test_r664_secret_in_any_case(p):
    assert pyguard.secret_reason(Path(p))


def test_r664_own_files_in_any_case(tmp_path, monkeypatch):
    monkeypatch.setenv("AURORA_HOME", str(tmp_path / "home"))
    h = Path(str(tmp_path.resolve() / "home"))
    assert pyguard.policy_reason(h.parent / "HOME" / "web-denylist.txt")
    assert not pyguard.policy_reason(h / "Workspace" / "x")


def test_r664_grep_excludes_any_case(monkeypatch):
    monkeypatch.setattr(guard, "WEB", True)
    assert "--exclude-dir=.[sS][sS][hH]" in pyguard.grep_excludes()


