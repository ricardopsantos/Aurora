"""R609 in the browser: Copy under the last reply puts the reply's text on the clipboard (1280, 360 px)."""
import pytest

pw = pytest.importorskip("playwright.sync_api")

from aurora.providers.base import TurnResult  # noqa: E402
from tests.test_web import app, call  # noqa: E402,F401  (fixture)
from tests.test_web_mobile import browser  # noqa: E402,F401  (fixture)
from tests.test_web_r426 import Sleepy  # noqa: E402

REPLY = "**Paris** is the capital"


class Streams(Sleepy):
    def turn(self, model, messages, system, tools_, on_text, cancel):
        on_text(REPLY); self.awake = True
        return self.results.pop(0)


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
def test_r609_copy_last_reply(browser, app, w, h, mobile):
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    page = ctx.new_page(); errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k');"
                         "window.__clip = null; Object.defineProperty(navigator, 'clipboard', {value: {writeText: async t => { window.__clip = t; }}});")
    page.goto(app.base + "/"); page.wait_for_selector("#model:not(:empty)")
    app.state["prov"] = Streams([TurnResult(text=REPLY, stop_reason="end")])
    page.fill("#text", "capital of France?"); page.click("#go")
    page.wait_for_selector(".acts button:has-text('Copy')")
    page.click(".acts button:has-text('Copy')")
    page.wait_for_selector(".acts button:has-text('Copied')")
    assert page.evaluate("window.__clip") == REPLY
    assert not errors
    ctx.close()
