"""R641-R644: Clear, the Context section and the status foot on the Commands window."""
import pytest

from tests.test_web import app, wait_for  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
def test_clear_and_status_on_the_commands_window(browser, app, w, h, mobile):  # noqa: F811
    pytest.importorskip("playwright.sync_api")
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    page.goto(app.base + "/")
    page.click("#cmd-btn")
    page.wait_for_selector("#more-body .mstat")
    ctx_rows = page.locator("#more-body section:has(h4:text-is('Context'))")
    assert all(ctx_rows.locator(f"[data-row='{n}']").count() == 1 for n in ("Compact", "Clear"))
    assert "Auto-compact" in ctx_rows.inner_text() and "used" in ctx_rows.locator(".mctx").inner_text()
    foot = page.inner_text("#more-body .mstat")
    assert "local" in foot and "Sandbox" in foot
    assert page.evaluate("document.getElementById('more').scrollWidth <= document.getElementById('more').clientWidth + 1")
    import os
    if os.environ.get("AURORA_SHOT"):
        page.set_viewport_size({"width": w, "height": 1100})
        page.screenshot(path=f"{os.environ['AURORA_SHOT']}-{w}.png")
    assert page.locator("#more-body button.mrow[data-row='Status']").count() == 0
    app.e.messages.append({"role": "user", "content": "hi"})
    page.click("#more-body button.mrow[data-row='Clear']")
    page.click("#cf-no")
    assert app.e.messages and page.locator("#more[open]").count() == 1
    page.click("#more-body button.mrow[data-row='Clear']")
    page.click("#cf-yes")
    assert wait_for(lambda: not app.e.messages)
    assert not errors
    ctx.close()


BASE = {"model": "local", "provider": "p", "loaded": "", "limit": 1000, "used": 100, "busy": False, "queued": 0,
        "sandbox": True, "version": "2.0.1", "auto_compact": True, "compact_pct": 80, "fallback": False,
        "compactions": 0, "cost": None, "local": True}


def _open(browser, app, status):  # noqa: F811
    pytest.importorskip("playwright.sync_api")
    ctx = browser.new_context(viewport={"width": 360, "height": 700})
    page = ctx.new_page()
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    page.route("**/api/status", lambda r: r.fulfill(json={**BASE, **status}))
    page.goto(app.base + "/")
    page.wait_for_function("document.getElementById('ver-code').textContent !== ''")
    page.click("#cmd-btn")
    page.wait_for_selector("#more-body .mstat")
    return ctx, page


@pytest.mark.parametrize("used,limit,level,head", [(690, 1000, "", "69% used"), (700, 1000, "high", "70% used"),
                                                    (900, 1000, "full", "90% used"), (1500, 1000, "full", "150% used"),
                                                    (500, 0, "", "500 tokens used")])
def test_r643_meter(browser, app, used, limit, level, head):  # noqa: F811
    ctx, page = _open(browser, app, {"used": used, "limit": limit, "compactions": 2})
    meter = page.locator("#more-body .mctx")
    assert meter.get_attribute("class") == ("mctx " + level).strip()
    text = meter.inner_text()
    assert head in text and "compacted 2 times" in text
    assert page.locator("#more-body .mbar").count() == (1 if limit else 0)
    if limit:
        assert page.evaluate("(() => { const b = document.querySelector('#more-body .mbar');"
                             " return b.firstElementChild.offsetWidth <= b.offsetWidth; })()")
    else:
        assert "limit unknown" in text
    ctx.close()


def test_r643_section_holds_every_context_control_and_load_context(browser, app, monkeypatch):  # noqa: F811
    monkeypatch.setattr("aurora.web.core._context_file", lambda: "context.md")
    ctx, page = _open(browser, app, {})
    names = page.eval_on_selector_all("#more-body [data-row]", "a => a.map(x => x.dataset.row)")
    section = page.locator("#more-body section:has(h4:text-is('Context'))")
    for n in ("Compact", "Clear", "Load context"):
        assert names.count(n) == 1 and section.locator(f"[data-row='{n}']").count() == 1
    for n in ("Auto-compact", "Compact at"):
        assert section.locator(f".mrow:has-text('{n}')").count() >= 1
        assert page.locator(f"#more-body section:not(:has(h4:text-is('Context'))) .mrow:has-text('{n}')").count() == 0
    ctx.close()


def test_r643_compact_and_clear_wait_for_the_reply(browser, app):  # noqa: F811
    ctx, page = _open(browser, app, {"busy": True, "queued": 2})
    for n in ("Compact", "Clear"):
        assert page.locator(f"#more-body [data-row='{n}']").is_disabled()
    assert "replying, 2 waiting" in page.inner_text("#more-body .mstat")
    assert page.locator("#more-body .mdot.busy").count() == 1
    ctx.close()


@pytest.mark.parametrize("status,line,dot", [
    ({"loaded": "/models/Some-Model.gguf"}, "p · ready", "on"),
    ({}, "p · asleep, wakes when you send", ""),
    ({"local": False, "model": "remote-1"}, "p · ready", "on"),
])
def test_r644_foot_says_what_answers(browser, app, status, line, dot):  # noqa: F811
    ctx, page = _open(browser, app, status)
    foot = page.inner_text("#more-body .mstat")
    assert line in foot and "v2.0.1" in foot and "this chat" not in foot
    assert ("Some-Model.gguf" in foot) == bool(status.get("loaded")) and "/models/" not in foot
    assert page.locator("#more-body .mdot").get_attribute("class") == ("mdot " + dot).strip()
    assert page.locator("#more-body .mtags .off").count() == 0
    assert page.locator("#more-body h4:text-is('Status')").count() == 0
    ctx.close()


def test_r644_foot_warns_without_a_sandbox_and_shows_cost(browser, app):  # noqa: F811
    ctx, page = _open(browser, app, {"sandbox": False, "cost": 0.0123, "local": False, "model": "m"})
    assert page.inner_text("#more-body .mtags .off") == "Sandbox off"
    assert "$0.0123 this chat" in page.inner_text("#more-body .mstat")
    ctx.close()
