"""R623-R624: Rewind, Copy chat, More… and the switch look."""
import threading
import time

import pytest

from aurora import rewind
from aurora.web.core import WebSession
from tests.test_web import app, call, wait_for  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)


def test_status_and_auth(app):
    code, s = call(app, "/api/status")
    assert code == 200 and s["model"] == "local" and isinstance(s["fallback"], bool)
    for p in ("/api/status", "/api/rewind"):
        assert call(app, p, token="bad")[0] == 401
    for p in ("/api/ask", "/api/option", "/api/rewind"):
        assert call(app, p, {}, token="bad")[0] == 401


def test_options_are_the_web_pages_own_and_survive(app):
    cfg = (app.tmp / "config.yaml").read_text()
    for body in ({"auto_compact": False}, {"fallback": True}, {"compact_pct": 60}):
        assert call(app, "/api/option", body)[0] == 200
    assert (app.e.auto_compact, app.e.model_fallback, app.e.auto_compact_threshold_pct) == (False, True, 60.0)
    assert (app.tmp / "config.yaml").read_text() == cfg
    app.e.auto_compact, app.e.model_fallback, app.e.auto_compact_threshold_pct = True, False, 80.0
    WebSession(app.e)
    assert (app.e.auto_compact, app.e.model_fallback, app.e.auto_compact_threshold_pct) == (False, True, 60.0)
    for bad in ({}, {"redact": False}, {"auto_compact": 1}, {"compact_pct": 5}, {"compact_pct": True}, {"fallback": True, "auto_compact": True}):
        assert call(app, "/api/option", bad)[0] == 400, bad


def test_rewind_only_to_a_listed_checkpoint(app, tmp_path, monkeypatch):
    w = tmp_path / "work"
    w.mkdir()
    monkeypatch.chdir(w)
    (w / "a.txt").write_text("one")
    assert rewind.checkpoint("first")
    (w / "a.txt").write_text("two")
    (w / "new.txt").write_text("x")
    cps = call(app, "/api/rewind")[1]["checkpoints"]
    cid = next(c["id"] for c in cps if c["label"] == "first")
    assert "two" in call(app, "/api/rewind?id=" + cid)[1]["diff"]
    for bad in ("HEAD", "--all", "", "master"):
        assert call(app, "/api/rewind", {"id": bad})[0] == 404, bad
    assert call(app, "/api/rewind?id=HEAD")[0] == 404
    app.s.busy = True
    assert call(app, "/api/rewind", {"id": cid})[0] == 409
    app.s.busy = False
    assert (w / "a.txt").read_text() == "two"
    assert call(app, "/api/rewind", {"id": cid})[0] == 200
    assert (w / "a.txt").read_text() == "one" and not (w / "new.txt").exists()
    back = next(c["id"] for c in call(app, "/api/rewind")[1]["checkpoints"] if "before /rewind" in c["label"])
    assert call(app, "/api/rewind", {"id": back})[0] == 200
    assert (w / "a.txt").read_text() == "two"


def test_side_ask_works_while_busy_and_stays_out_of_the_chat(app, monkeypatch):
    monkeypatch.setattr(app.e, "quick_ask", lambda t, on, cancel=None: "answer to " + t)
    app.s.busy = True
    before = list(app.e.messages)
    assert call(app, "/api/ask", {"text": " why? "}) == (200, {"ok": True, "answer": "answer to why?"})
    assert app.e.messages == before
    for bad in (None, "", "x" * 8001, 5):
        assert call(app, "/api/ask", {"text": bad})[0] == 409
    app.s._ask_lock.acquire()
    assert call(app, "/api/ask", {"text": "x"})[0] == 409
    app.s._ask_lock.release()
    app.s.busy = False

    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(app.e, "quick_ask", boom)
    assert call(app, "/api/ask", {"text": "x"})[0] == 409
    assert app.s._ask_lock.acquire(blocking=False)


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
def test_page(browser, app, monkeypatch, w, h, mobile):
    pytest.importorskip("playwright.sync_api")
    monkeypatch.setattr(app.e, "quick_ask", lambda t, on, cancel=None: "<b>42</b>")
    call(app, "/api/notes/create", {"title": "Alpha", "text": "A", "type": "skills"})
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k'); window.__clip = '';"
                         "window.ClipboardItem = undefined; Object.defineProperty(navigator, 'clipboard', {value: {writeText: async t => { window.__clip = t; }}});")
    page.goto(app.base + "/")
    assert wait_for(lambda: any(e["type"] == "reset" for e in app.s.events))
    page.wait_for_selector("#skills-btn", state="visible")
    page.fill("#text", "hello there")
    page.click("#go")
    assert wait_for(lambda: any(e["type"] == "done" for e in app.s.events))
    title = lambda t: page.wait_for_function(f"document.getElementById('more-h').textContent === '{t}' && document.getElementById('more').open")
    page.click("#cmd-btn")
    page.wait_for_selector("#more-body .mstat")
    assert page.locator("#more-body h4").all_inner_texts() == ["Chat", "Context", "Files", "Behaviour"]
    assert page.locator("#more-body .mrow:has-text('Load context')").count() == 0
    assert page.evaluate("document.getElementById('more').scrollWidth <= document.getElementById('more').clientWidth + 1")
    assert page.evaluate("getComputedStyle(document.querySelector('#more input[role=switch]')).width") == "40px"
    assert page.evaluate("[...document.querySelectorAll('#more-body .mrow')].every(r => r.scrollHeight <= r.clientHeight + 1)")
    page.click("#more-body .mrow:has-text('Copy chat')")
    page.wait_for_function("window.__clip.includes('You:\\nhello there')")
    page.wait_for_selector("#more-body .mrow:has-text('Copied')")
    page.locator("#more-body .mrow:has-text('Copy chat')").focus()     # arrows move, Esc goes one step back, the row keeps the focus
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Enter")
    title("Ask on the side")
    page.fill("#more-body textarea", "half a question")
    page.keyboard.press("Escape")
    title("Commands")
    page.wait_for_function("document.activeElement.dataset.row === 'Ask on the side'")
    page.keyboard.press("Enter")
    title("Ask on the side")
    assert page.input_value("#more-body textarea") == "half a question"
    gate = threading.Event()

    def slow(t, on, cancel=None):
        on("**par")
        while not gate.is_set() and not cancel():
            time.sleep(.02)
        return "stopped" if cancel() else "**bold** <b>42</b>"
    monkeypatch.setattr(app.e, "quick_ask", slow)
    page.click("#more-body .btn.primary")
    page.wait_for_selector("#more-body .ans:has-text('par')")
    page.click("#more-back")                                           # leaving does not lose the answer
    title("Commands")
    gate.set()
    page.click("#more-body .mrow:has-text('Ask on the side')")
    page.wait_for_selector("#more-body .ans strong:has-text('bold')")
    assert page.locator("#more-body .ans b").count() == 0 and page.inner_text("#more-body .askq") == "half a question"
    gate.clear()
    page.fill("#more-body textarea", "again")
    page.click("#more-body button:has-text('Ask')")
    page.click("#more-body button:has-text('Stop')")
    page.wait_for_selector("#more-body .ans:has-text('stopped')")
    page.go_back()                                                     # the phone's Back is "<"
    title("Commands")
    for name, h in (("What changed", "What changed"), ("Undo last change", "Undo last change"), ("Rewind", "Rewind")):
        page.click(f"#more-body button.mrow[data-row='{name}']")
        title(h)
        page.wait_for_function("!document.getElementById('more-body').innerText.includes('Loading')")
        page.click("#more-back")
        title("Commands")
        page.wait_for_selector("#more-body .mstat")
    page.route("**/api/option", lambda r: r.abort())                   # a failure is said in the window and the switch goes back
    page.locator("#more-body .mrow:has-text('Fallback') input").click()
    page.wait_for_selector("#more-msg:has-text('No connection')")
    assert not page.locator("#more-body .mrow:has-text('Fallback') input").is_checked()
    page.unroute("**/api/option")
    page.locator("#more-body .mrow:has-text('Fallback') input").check()
    assert wait_for(lambda: app.e.model_fallback is True)
    assert page.evaluate("document.querySelector('#more-body select').offsetWidth") == 96
    page.locator("#more-body .mrow:has-text('Auto-compact') input").uncheck()
    page.wait_for_selector("#more-body div.mrow", state="hidden")
    page.locator("#more-body .mrow:has-text('Auto-compact') input").check()
    page.select_option("#more-body select", "70")
    assert wait_for(lambda: app.e.auto_compact_threshold_pct == 70.0)
    url = page.url
    page.click("#more-close")
    page.wait_for_function("!document.getElementById('more').open && !(history.state && history.state.more)")
    page.click("#cmd-btn")
    title("Commands")
    page.go_back()
    page.wait_for_function("!document.getElementById('more').open")
    assert page.url == url
    page.route("**/api/status", lambda r: r.abort())                   # offline: the window opens and says so
    page.click("#cmd-btn")
    page.wait_for_selector("#more-body button:has-text('Try again')")
    page.unroute("**/api/status")
    page.click("#more-body button:has-text('Try again')")
    page.wait_for_selector("#more-body .mstat")
    page.click("#more-close")
    page.evaluate("post('/api/no-such-address', {})")        # R625
    page.wait_for_selector("text=not restarted yet", state="attached")
    # R629: read a skill before switching it on
    page.click("#skills-btn")
    page.click("#skills-list button[aria-label='Read Alpha']")
    title("Alpha")
    assert "A" in page.inner_text(".skilltext") and not page.locator("#more-body input").first.is_checked()
    page.locator("#more-body .mrow:has-text('On in this chat') input").check()
    page.locator("#more-body .mrow:has-text('On in new chats') input").check()
    assert wait_for(lambda: len(app.s.skills()) == 1)
    page.click("#more-back")
    page.wait_for_selector("#skills-list:not([hidden]) small:has-text('on in new chats')")
    assert page.locator("#skills-list input").first.is_checked()
    page.click("#skills-list button[aria-label='Read Alpha']")
    page.click("#more-body .mrow:has-text('Open in Notes')")
    page.wait_for_function("document.getElementById('note-title').value === 'Alpha' && location.search.includes('notes=')")
    page.evaluate("closePanel()")
    page.wait_for_function("!document.body.dataset.panel")
    assert page.locator("#cost").is_hidden()                 # R626: a local model
    for v, shown in ((0, "$0.00"), (0.004, "<$0.01"), (1.5, "$1.50")):
        page.evaluate("v => ctx({used: 900, limit: 128000, cost: v})", v)
        assert page.locator("#cost").inner_text() == shown
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click("#cost")
    page.wait_for_selector("#view[open]")
    page.evaluate("document.getElementById('view').close(); ctx({})")
    assert page.locator("#cost").is_hidden()
    page.click("#skills-btn")
    page.wait_for_selector("#skills-list input[role=switch]")
    assert page.evaluate("getComputedStyle(document.querySelector('#skills-list input')).width") == "40px"
    page.screenshot(path=str(app.tmp / "s.png"))
    assert not errors
    ctx.close()


def test_cost_is_only_for_a_priced_model_that_is_not_local(app, monkeypatch):
    from types import SimpleNamespace as N
    from aurora import service
    cfg = {"providers": {"a": {"base_url": "http://127.0.0.1:1"}, "b": {"base_url": ["http://192.168.1.2", "https://api.example.com"]},
                         "c": {"base_url": "https://api.example.com/v1"}, "d": {}}}
    assert [service.provider_is_local(cfg, x) for x in ("a", "b", "c", "d", "zz")] == [True, False, False, False, False]
    assert app.s.state()["context"]["cost"] is None
    monkeypatch.setattr(app.e, "cfg", {**app.e.cfg, **cfg})
    for prov, known, want in (("c", True, 1.25), ("c", False, None), ("a", True, None)):
        monkeypatch.setattr(app.e, "current", {"model": "m", "provider": prov})
        assert app.s._cost_shown(N(cost_known=known, cost_usd=1.25)) == want


def test_a_new_chat_starts_at_zero_but_the_budget_counter_runs_on(app):
    call(app, "/api/send", {"text": "hi"})
    assert wait_for(lambda: any(e["type"] == "done" for e in app.s.events) and not app.s.busy)
    app.e._cost = 2.0
    assert app.s.usage()["session_cost"] == 2.0
    assert app.s.new_chat()[0]
    assert app.s.usage()["session_cost"] == 0.0 and app.e._cost == 2.0
    app.e._cost = 2.5
    assert app.s.usage()["session_cost"] == 0.5


def test_rewind_and_undo_pages(browser, app, tmp_path, monkeypatch):
    w = tmp_path / "work"
    w.mkdir()
    monkeypatch.chdir(w)
    (w / "a.txt").write_text("one\n")
    assert rewind.checkpoint("write a.txt")
    (w / "a.txt").write_text("two\n")
    assert all(isinstance(c["ts"], int) for c in call(app, "/api/rewind")[1]["checkpoints"])
    ctx = browser.new_context(viewport={"width": 360, "height": 640}, is_mobile=True, has_touch=True)
    page = ctx.new_page()
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    page.goto(app.base + "/")
    assert wait_for(lambda: any(e["type"] == "reset" for e in app.s.events))
    page.click("#cmd-btn")
    page.click("#more-body button[data-row='Rewind']")
    app.s.busy = True                                                  # known before, not after, confirming
    page.click("#more-body .ckpt")
    page.wait_for_selector("#more-body .btn.danger:disabled")
    assert "1 file change" in page.inner_text("#more-body") or "reply is running" in page.inner_text("#more-body")
    app.s.busy = False
    page.click("#more-body .btns button:has-text('Cancel')")           # Cancel returns to the list
    page.click("#more-body .ckpt")
    page.wait_for_selector("#more-body .mdiff .da:has-text('+two')")
    page.click("#more-body .btn.danger")
    page.wait_for_function("!document.getElementById('more').open")
    assert (w / "a.txt").read_text() == "one\n"
    ctx.close()


def test_chat_text_leaves_out_tools_and_note_text(app):
    app.e.session.log("user", text="[Note: Secret plan]\nhidden body\n[End of note]\n\nhello")
    app.e.session.log("tool", name="run_command", args={}, output="tool output")
    app.e.session.log("assistant", text="hi", model="m")
    t = call(app, "/api/chat-text")[1]["text"]
    assert "hello" in t and "Aurora:\nhi" in t and "tool output" not in t and "hidden body" not in t
    for p in ("/api/chat-text", "/api/ask"):
        assert call(app, p, token="bad")[0] == 401
    assert call(app, "/api/ask/stop", {}, token="bad")[0] == 401
