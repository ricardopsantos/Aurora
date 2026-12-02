"""R617: a command the web denylist refuses is shown as a card with Copy; the model is told it was policy."""
import types

import pytest

from aurora.web import core
from tests.test_web import app, call, wait_for  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)

CMD = "ssh -p 2222 someone@host 'df -h /'"


def _approve(tool, args):
    seen = []
    s = types.SimpleNamespace(auto=True, emit=lambda t, **k: seen.append((t, k)), ask=lambda *a: pytest.fail("asked"))
    fe = core.WebFrontend.__new__(core.WebFrontend)
    fe.s = s
    fe.flush = lambda: None
    return fe.approve(tool, args, ""), seen


def test_refused_with_the_command_and_a_clear_reason():
    (ans, why), seen = _approve("run_command", {"command": CMD, "cwd": "/tmp"})
    assert ans == "n" and "not a connection" in why and "Do not retry" in why
    assert seen[0][1]["blocked"] == {"command": CMD, "cwd": "/tmp", "redacted": False} and seen[0][1]["rule"]


def test_a_refused_file_call_has_no_card():
    (ans, _), seen = _approve("read_file", {"path": "/home/x/.ssh/id"})
    assert ans == "n" and "blocked" not in seen[0][1]


def test_hidden_characters_are_written_out():
    b = core.blocked_command("run_command", {"command": "ssh a\u202eb\u200b\tc\u00a0d\re"})
    assert b["command"] == "ssh a\\u{202e}b\\u{200b}\\u{0009}c\\u{00a0}d\\u{000d}e"


def test_secret_is_redacted_and_long_command_has_no_card():
    key = "sk-ant-api03-" + "aB3dE5fG7h" * 9
    b = core.blocked_command("run_command", {"command": f"ssh h 'K={key} x'"})
    assert b["redacted"] and key not in b["command"]
    assert core.blocked_command("run_command", {"command": "ssh " + "x" * 9000}) is None


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
@pytest.mark.parametrize("path", ["/", "/paper"])
def test_card_in_the_page(browser, app, w, h, mobile, path):
    pytest.importorskip("playwright.sync_api")
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k');"
                         "window.__clip = null; Object.defineProperty(navigator, 'clipboard', {value: {writeText: async t => { window.__clip = t; }}});")
    page.goto(app.base + path)
    page.wait_for_selector("#model:not(:empty)", state="attached")
    assert wait_for(lambda: any(e["type"] == "reset" for e in app.s.events))   # a new browser starts a new chat
    cmd = CMD + " # <img src=x onerror=alert(1)>"
    app.s.emit("notify", text="denied", rule="ssh", blocked={"command": cmd, "cwd": "", "redacted": False})
    page.wait_for_selector(".blocked pre")
    assert page.inner_text(".blocked pre") == cmd and page.locator(".blocked img").count() == 0
    assert page.locator(".blocked button").count() == 1
    page.click(".blocked button:has-text('Copy')")
    page.wait_for_selector(".blocked button:has-text('Copied')")
    assert page.evaluate("window.__clip") == cmd
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    app.s.emit("notify", text="denied", rule="ssh", blocked={"command": "ssh <secret>", "cwd": "", "redacted": True})
    page.wait_for_selector(".blocked >> nth=1")
    assert page.locator(".blocked >> nth=1").locator("button").count() == 0
    assert not errors
    ctx.close()
