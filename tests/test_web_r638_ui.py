"""R638: the Settings screen: rows with switches, the whole row toggles, nothing overflows."""
import pytest

from tests.test_web import app  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)
from tests.test_web_r637 import _chats, _open


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
def test_settings_rows(browser, app, w, h, mobile):  # noqa: F811
    _chats(1)
    ctx, page = _open(browser, app, w, h, mobile)
    page.click("#settings-btn")
    page.wait_for_selector("#settings.panel[open]")
    assert page.locator("#settings input[type=checkbox]:not([role=switch])").count() == 0
    assert page.locator("#voice-card #voice-lang").count() == 1
    heights = page.eval_on_selector_all("#settings .set-item", "rs => rs.map(r => r.getBoundingClientRect().height)")
    assert min(heights) >= 55.5
    assert page.evaluate("(d => d.scrollWidth - d.clientWidth)(document.querySelector('#settings'))") <= 0
    on = page.is_checked("#md-on")
    page.click("text=Formatted replies")                 # the name toggles it too
    assert page.is_checked("#md-on") != on
    page.click("text=Formatted replies")
    assert page.is_hidden("#temp")
    page.check("#temp-on")
    assert page.is_visible("#temp") and page.inner_text("#temp-val") == "0.70"
    assert not page.errors, page.errors
    ctx.close()
