"""R655: the Files list is the tab's own. R656: the status stays at the bottom of the Commands window."""
import pytest

from tests.test_web import app  # noqa: F401
from tests.test_web_mobile import browser  # noqa: F401


def _page(browser, app, w, h):  # noqa: F811
    pytest.importorskip("playwright.sync_api")
    ctx = browser.new_context(viewport={"width": w, "height": h})
    page = ctx.new_page()
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    page.goto(app.base + "/")
    page.wait_for_function("document.getElementById('ver-code').textContent !== ''")
    return ctx, page


def test_r655_a_late_list_does_not_replace_the_tab_that_was_picked(browser, app):  # noqa: F811
    from aurora.web import attach
    (attach.outputs_dir() / "a.txt").write_text("x")
    ctx, page = _page(browser, app, 1280, 800)
    # the first (Input) list is held back until after the Outputs one has arrived
    page.evaluate("""() => { const f = window.fetch; window.fetch = (u, o) => String(u).includes('kind=input')
        ? new Promise(r => setTimeout(r, 800)).then(() => f(u, o)) : f(u, o); }""")
    page.click("#files-btn")
    page.click("#fl-tabs .tab[data-kind=outputs]")
    page.wait_for_selector("#fl-list .fl-row")
    page.wait_for_timeout(1200)
    assert page.locator("#fl-list .fl-row").count() == 1
    ctx.close()


@pytest.mark.parametrize("w,h", [(1280, 800), (390, 780), (320, 568)])
def test_r656_the_status_is_always_in_view(browser, app, w, h):  # noqa: F811
    ctx, page = _page(browser, app, w, h)
    status = {"model": "local", "provider": "box", "loaded": "/m/Some-Long-Model-Name-27B-Instruct-Q4_K_M.gguf", "limit": 1000,
              "used": 100, "busy": False, "queued": 0, "sandbox": True, "version": "2.0.1", "auto_compact": True,
              "compact_pct": 80, "fallback": False, "compactions": 0, "cost": 0.0123, "local": True, "empty": False}
    page.route("**/api/status", lambda r: r.fulfill(json=status))
    page.click("#cmd-btn")
    page.wait_for_selector("#more-body .mstat")
    seen = """(() => { const b = document.getElementById('more-body').getBoundingClientRect(),
        f = document.querySelector('#more-body .mstat').getBoundingClientRect();
        return {inside: f.top >= b.top && f.bottom <= b.bottom + 1, gap: b.bottom - f.bottom, share: f.height / b.height}; })()"""
    for top in (0, 300, 99999):
        page.evaluate(f"document.getElementById('more-body').scrollTop = {top}")
        s = page.evaluate(seen)
        assert s["inside"] and s["gap"] < 2 and s["share"] < 0.25, (top, s)
    # the last row is not hidden under it, and a focused row is scrolled clear of it
    clear = """(() => { const r = [...document.querySelectorAll('#more-body .mrow')].filter(x => !x.hidden).pop().getBoundingClientRect();
        return r.bottom <= document.querySelector('#more-body .mstat').getBoundingClientRect().top + 1; })()"""
    assert page.evaluate(clear)
    page.evaluate("document.getElementById('more-body').scrollTop = 0")
    page.locator("#more-body [data-row='Rewind']").focus()
    assert page.evaluate("document.activeElement.getBoundingClientRect().bottom <="
                         " document.querySelector('#more-body .mstat').getBoundingClientRect().top + 1")
    ctx.close()
