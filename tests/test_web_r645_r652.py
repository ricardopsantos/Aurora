"""R645-R652: compacting never loses history silently; the Commands window's Context section stays true."""
import time

import pytest

from aurora.providers.base import ProviderError
from tests import loop
from tests.test_web import app, call, wait_for  # noqa: F401
from tests.test_web_mobile import browser  # noqa: F401
from tests.test_web_r641_r642 import BASE

TALK = [{"role": "user", "content": "keep this " * 20}, {"role": "assistant", "content": "and this"}] * 3


def _said(app):  # noqa: F811
    return " ".join(e.get("text", "") for e in app.s.events if e["type"] == "notify")


def _compact(app):  # noqa: F811
    assert call(app, "/api/command", {"name": "compact"})[0] == 200
    assert wait_for(lambda: not app.s.busy)


@pytest.mark.parametrize("answer", [ProviderError("model is down"), ""])
def test_r646_compact_without_a_summary_changes_nothing(app, monkeypatch, answer):  # noqa: F811
    def summary(*a, **k):
        if isinstance(answer, Exception):
            raise answer
        return answer
    loop.summaries(monkeypatch, app.e, summary)
    app.e.messages[:] = [dict(m) for m in TALK]
    _compact(app)
    assert app.e.messages == TALK and app.e.compactions == 0
    assert "nothing was changed" in _said(app) and "folded" not in _said(app)


def test_r646_full_turn_without_a_summary_changes_nothing(app, monkeypatch):  # noqa: F811
    import dataclasses
    def dead(*a, **k):
        raise ProviderError("down")
    real = app.e.context_stats
    app.e.auto_compact, app.e.auto_compact_threshold_pct, app.e.compact_keep_recent_tokens = True, 200, 1
    app.e.messages[:] = [dict(m) for m in TALK]
    loop.summaries(monkeypatch, app.e, dead)
    monkeypatch.setattr(app.e, "context_stats", lambda: dataclasses.replace(real(), used=95, limit=100))
    assert call(app, "/api/send", {"text": "hello " * 20})[0] == 200
    assert wait_for(lambda: not app.s.busy and any(e["type"] == "done" for e in app.s.events))
    assert app.e.messages[:len(TALK)] == TALK and "could not be summarised" in _said(app)


def test_r647_stop_cancels_a_compact(app, monkeypatch):  # noqa: F811
    def slow(*a, cancel=None, **k):
        end = time.monotonic() + 5
        while not (cancel and cancel()) and time.monotonic() < end:
            time.sleep(.02)
        return "half a summary"
    loop.summaries(monkeypatch, app.e, slow)
    app.e.messages[:] = [dict(m) for m in TALK]
    t0 = time.monotonic()
    assert call(app, "/api/command", {"name": "compact"})[0] == 200
    time.sleep(.2)
    assert call(app, "/api/stop", {})[0] == 200
    assert wait_for(lambda: not app.s.busy)
    assert time.monotonic() - t0 < 4 and app.e.messages == TALK and "compact stopped" in _said(app)
    loop.summaries(monkeypatch, app.e, lambda *a, **k: "whole summary")
    _compact(app)                       # the earlier Stop does not stop this one
    assert "whole summary" in str(app.e.messages)


def test_r652_status_estimates_what_fills_the_context(app):  # noqa: F811
    app.e.system = "s" * 400
    app.e.messages[:] = [{"role": "user", "content": "[Note: n]\n" + "n" * 800 + "\n[End of note]\n\nhi there"},
                         {"role": "assistant", "content": "c" * 1200}]
    s = call(app, "/api/status")[1]
    assert s["parts"]["system"] == 100 and 200 <= s["parts"]["attached"] <= 215 and 300 <= s["parts"]["chat"] <= 305
    assert s["empty"] is False
    app.e.messages[:] = []
    assert call(app, "/api/status")[1]["empty"] is True


def _page(browser, app, status, size=(360, 700)):  # noqa: F811
    pytest.importorskip("playwright.sync_api")
    ctx = browser.new_context(viewport={"width": size[0], "height": size[1]})
    page = ctx.new_page()
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    sent = []
    page.route("**/api/status", lambda r: r.fulfill(json={**BASE, "empty": False, "parts": {"system": 20, "attached": 0, "chat": 50}, **status}))
    page.on("request", lambda q: sent.append(q.post_data) if q.url.endswith("/api/command") else None)
    page.goto(app.base + "/")
    page.wait_for_function("document.getElementById('ver-code').textContent !== ''")
    return ctx, page, sent


def _commands(page):
    page.click("#cmd-btn")
    page.wait_for_selector("#more-body .mstat")


def test_r648_compact_asks_first(browser, app):  # noqa: F811
    ctx, page, sent = _page(browser, app, {})
    _commands(page)
    page.click("#more-body [data-row='Compact']")
    assert "cannot be undone" in page.inner_text("#confirm")
    page.click("#cf-no")
    assert not [d for d in sent if "compact" in d] and page.locator("#more[open]").count() == 1
    page.click("#more-body [data-row='Compact']")
    page.click("#cf-yes")
    page.wait_for_timeout(300)
    assert [d for d in sent if "compact" in d]
    ctx.close()


def test_r649_the_open_window_follows_the_state_and_marks_the_threshold(browser, app):  # noqa: F811
    now = {"busy": True}
    ctx, page, _ = _page(browser, app, {})
    page.route("**/api/status", lambda r: r.fulfill(json={**BASE, "empty": False, **now}))
    _commands(page)
    compact = page.locator("#more-body [data-row='Compact']")
    assert compact.is_disabled() and "Wait for the reply" in compact.inner_text()
    assert page.eval_on_selector("#more-body .mbar b", "b => b.style.left") == "80%"
    now.update(busy=False, used=750)
    page.wait_for_selector("#more-body [data-row='Compact']:not([disabled])", timeout=5000)
    assert "75% used" in page.inner_text("#more-body .mctx") and "Compacts at 80%" in page.inner_text("#more-body .mctx")
    assert page.locator("#more-body .mstat").count() == 1
    page.select_option("#more-body select", "60")
    page.wait_for_function("document.querySelector('#more-body .mbar b').style.left === '60%'")
    ctx.close()


def test_r649_empty_chat_has_nothing_to_compact(browser, app):  # noqa: F811
    ctx, page, _ = _page(browser, app, {"empty": True, "auto_compact": False})
    _commands(page)
    compact = page.locator("#more-body [data-row='Compact']")
    assert compact.is_disabled() and "Nothing to summarise" in compact.inner_text()
    assert page.locator("#more-body .mbar b").count() == 0 and "Auto-compact is off" in page.inner_text("#more-body .mctx")
    ctx.close()


def test_r650_clear_names_itself(browser, app):  # noqa: F811
    ctx, page, _ = _page(browser, app, {})
    _commands(page)
    page.click("#more-body [data-row='Clear']")
    assert "Clear this chat?" in page.inner_text("#confirm") and page.inner_text("#cf-yes") == "Clear"
    ctx.close()


@pytest.mark.parametrize("size", [(1280, 800), (360, 640)])
def test_r651_r652_the_header_meter_opens_the_context_section(browser, app, size):  # noqa: F811
    ctx, page, _ = _page(browser, app, {}, size)
    page.click("#ctx")
    page.wait_for_selector("#more-body .mstat")
    page.wait_for_timeout(100)
    assert page.evaluate("(() => { const h = [...document.querySelectorAll('#more-body h4')].find(x => x.textContent === 'Context');"
                         " const b = document.getElementById('more-body').getBoundingClientRect(), r = h.getBoundingClientRect();"
                         " return r.top >= b.top - 2 && r.top < b.bottom; })()")
    lefts = page.eval_on_selector_all("#more-body section:has(h4:text-is('Context')) .mrow:not([hidden]) .grow",
                                      "a => a.map(x => Math.round(x.getBoundingClientRect().left))")
    assert len(lefts) >= 4 and max(lefts) - min(lefts) <= 2, lefts
    assert page.locator("#more-body [data-row='Usage and cost'] svg").count() == 1
    parts = page.inner_text("#more-body .mparts")
    assert "Instructions" in parts and "Conversation" in parts and "Notes and files" not in parts
    page.click("#more-body [data-row='Usage and cost']")
    page.wait_for_selector("#view-title:has-text('Usage and cost')")
    ctx.close()


def test_r658_new_chat_leaves_the_old_chat_resumable(app):  # noqa: F811
    assert call(app, "/api/send", {"text": "remember kiwi"})[0] == 200
    assert wait_for(lambda: not app.s.busy and len(app.e.messages) >= 2)
    old = app.e.session.id
    assert call(app, "/api/command", {"name": "clear"})[0] == 200 and app.e.session.id != old
    assert call(app, "/api/resume", {"id": old})[0] == 200
    assert "kiwi" in str(app.e.messages)
