"""R673: a refused clipboard says the session id instead of doing nothing."""
import pytest

from tests.test_web import app  # noqa: F401
from tests.test_web_mobile import browser  # noqa: F401


@pytest.mark.parametrize("clipboard", ["{ writeText: () => Promise.reject(new Error('denied')) }", "undefined"])
def test_r673_a_refused_clipboard_shows_the_session_id(browser, app, clipboard):  # noqa: F811
    ctx = browser.new_context(viewport={"width": 1280, "height": 740})
    page, errors = ctx.new_page(), []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k'); "
                         f"Object.defineProperty(navigator, 'clipboard', {{ value: {clipboard}, configurable: true }})")
    page.goto(app.base + "/v1")
    page.wait_for_selector("#sid:not([hidden])")
    page.click("#sid")
    page.wait_for_function("document.getElementById('log').innerText.includes('could not copy')")
    assert page.get_attribute("#sid", "data-full") in page.inner_text("#log") and not errors
    ctx.close()
