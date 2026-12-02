"""R603: `aurora --help` names every flag the entry point parses."""
import re
from pathlib import Path

from aurora.man import man_page

MAIN = Path(__file__).resolve().parent.parent / "aurora" / "__main__.py"


def _plain(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def test_every_parsed_flag_is_in_the_manual():
    flags = set(re.findall(r'"(-{1,2}[a-zA-Z][a-z-]*)"', MAIN.read_text()))
    assert {"--web", "--bind", "--port", "--workspace", "--version"} <= flags
    page = _plain(man_page())
    missing = sorted(f for f in flags if not re.search(rf"(?<![\w-]){re.escape(f)}(?![\w-])", page))
    assert not missing, f"flags parsed in __main__.py but not in --man: {missing}"


def test_the_web_defaults_in_the_manual_match_the_code():
    src = MAIN.read_text()
    page = _plain(man_page())
    assert '"--port": "9592"' in src and "default 9592" in page
    assert '"--bind": "127.0.0.1"' in src and "default 127.0.0.1" in page
