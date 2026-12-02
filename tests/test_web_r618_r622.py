"""R618-R622: skill switches, the will-not-fit warning, plain auto-compact, queue edit / send now, quoted deletes."""
import types

import pytest

from aurora.web import core, notes
from tests.test_web import app, call, wait_for  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)
from tests.test_web_r401 import _seen
from tests.test_web_r460 import _say


def _skill(app, title, text, kind="skills"):
    return call(app, "/api/notes/create", {"title": title, "text": text, "type": kind})[1]["id"]


def _ids(app):
    return [x["id"] for x in call(app, "/api/state")[1]["skills"]]


def test_r618_on_off_and_resume(app):
    seen = _seen(app, 9)
    a, b = _skill(app, "A", "ALPHA TEXT"), _skill(app, "B", "BETA TEXT")
    assert _ids(app) == []
    for n in (a, b):
        assert call(app, "/api/skills", {"id": n, "on": True})[0] == 200
    assert call(app, "/api/skills", {"id": a, "on": False})[0] == 200
    s = _say(app, seen, "one")
    assert "ALPHA TEXT" not in s and "BETA TEXT" in s
    sid = app.e.session.id
    assert call(app, "/api/new", {})[0] == 200
    assert _ids(app) == []
    assert call(app, "/api/resume", {"id": sid})[0] == 200
    assert _ids(app) == [b]


def test_r618_refusals(app):
    p = _skill(app, "P", "x", "personal")
    assert call(app, "/api/skills", {"id": p, "on": True})[0] == 200        # R632: any kind of note
    assert call(app, "/api/skills", {"id": p, "on": False})[0] == 200
    assert call(app, "/api/skills", {"id": p, "default": True})[0] == 409
    assert call(app, "/api/skills", {"id": "0" * 12, "on": True})[0] == 404
    assert call(app, "/api/skills", {"id": "../x", "on": True})[0] == 404
    assert call(app, "/api/skills", {"id": p})[0] == 400
    assert call(app, "/api/skills", {"id": p, "on": True}, token="bad")[0] == 401
    assert call(app, "/api/skills", {"id": _skill(app, "L", "x" * 20_001), "on": True})[0] == 409
    s = _skill(app, "S", "x")
    app.s.busy = True                                     # R634: also while a reply runs
    assert call(app, "/api/skills", {"id": s, "on": True})[0] == 200
    app.s.busy = False
    assert _ids(app) == [s]


def test_r618_must_fit(app, monkeypatch):
    s, t = _skill(app, "S", "word " * 600), _skill(app, "T", "word " * 600)
    monkeypatch.setattr(app.e, "context_stats", lambda: types.SimpleNamespace(used=0, limit=1200, local_model="", compactions=0))
    assert call(app, "/api/skills", {"id": s, "on": True})[0] == 200
    code, d = call(app, "/api/skills", {"id": t, "on": True})
    assert code == 409 and "left in the context" in d["error"]


def test_r618_defaults_and_an_empty_chat_forgets(app):
    a, b = _skill(app, "A", "ALPHA TEXT"), _skill(app, "B", "BETA TEXT")
    assert call(app, "/api/skills", {"id": a, "default": True})[0] == 200
    assert call(app, "/api/skills", {"id": b, "on": True})[0] == 200
    call(app, "/api/new", {})
    assert _ids(app) == [a]
    app.s._restore_context_notes()            # the same empty session's log must not bring B back
    assert _ids(app) == [a]
    assert call(app, "/api/skills", {"id": a, "default": False})[0] == 200
    call(app, "/api/new", {})
    assert _ids(app) == [] and not notes.listing(kind="skills")[0]["default"]


def test_r620_plain_notice():
    t = core.plain_notice("auto-compact: context was at 514% mid-task \u2014 folded 4 older message(s) and continued")
    assert "4 older messages were summarised" in t and "%" not in t
    assert "1 older message was" in core.plain_notice("auto-compact: folded 1 older message(s) \u2014 context was at 90%")
    assert core.plain_notice("price: 5") == "price: 5"


def test_r621_edit_and_now(app):
    app.s.busy = True
    for t in ("one", "two", "three"):
        assert app.s.send(t)[0]
    assert call(app, "/api/queue/edit", {"position": 2, "text": "one", "new": "x"})[0] == 409
    assert call(app, "/api/queue/edit", {"position": 2, "text": "two", "new": " "})[0] == 409
    assert call(app, "/api/queue/edit", {"position": 2, "text": "two", "new": "/clear"})[0] == 409
    assert call(app, "/api/queue/edit", {"position": 2, "text": "two", "new": "TWO"})[0] == 200
    assert call(app, "/api/queue/now", {"position": 9, "text": "three"})[0] == 409
    assert call(app, "/api/queue/now", {"position": 3, "text": "three"})[0] == 200
    assert [(q[0], q[2]) for q in app.s._queue] == [("three", "three"), ("one", "one"), ("TWO", "TWO")]
    assert app.s._stop is True
    app.s._queue[0] = ("note text + three", [], "three", None, None)
    assert call(app, "/api/queue/edit", {"position": 1, "text": "three", "new": "x"})[0] == 409
    app.s._queue = []


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
def test_page(browser, app, w, h, mobile):
    pytest.importorskip("playwright.sync_api")
    a = _skill(app, "Alpha <b>", "ALPHA TEXT")
    _skill(app, "Beta", "BETA TEXT")
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k');")
    page.goto(app.base + "/")
    page.wait_for_selector("#skills:not([hidden])")
    page.wait_for_function("document.querySelectorAll('#skills-list .skill').length === 2")
    assert wait_for(lambda: any(e["type"] == "reset" for e in app.s.events))   # a new browser starts a new chat
    page.wait_for_selector("#skills-btn", state="visible")            # R627: an icon in the message box, never open by itself
    assert page.locator(".crow #skills-btn").count() == 1 and not page.is_visible("#skills-list")
    page.click("#skills-btn")
    page.locator(".skill:has-text('Alpha <b>') input").check()
    page.wait_for_selector("#skills-n:has-text('1')")
    assert page.is_visible("#skills-list") and "1 on" in page.get_attribute("#skills-btn", "aria-label")
    r = page.locator("#skills-list").bounding_box()
    assert r["x"] >= 0 and r["x"] + r["width"] <= page.viewport_size["width"] and r["y"] >= 0
    page.keyboard.press("Escape")
    assert not page.is_visible("#skills-list")
    page.click("#skills-btn")
    page.mouse.click(200, 100)
    assert not page.is_visible("#skills-list")
    page.evaluate("document.getElementById('mic').hidden = false; document.getElementById('stop').hidden = false")
    assert page.evaluate("(() => { const c = document.querySelector('.crow').getBoundingClientRect(), b = [...document.querySelectorAll('.crow button')].filter(x => x.offsetParent).map(x => x.getBoundingClientRect()); return b.every((x, i) => x.left >= c.left - 1 && x.right <= c.right + 1 && (!i || x.left >= b[i-1].right - 1)); })()")
    assert _ids(app) == [a]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.reload()
    page.wait_for_selector("#skills-btn", state="visible")
    # R619
    page.evaluate("ctx({used: 950, limit: 1000})")
    page.fill("#text", "hello " * 40)
    page.click("#go")
    page.wait_for_selector("#nofit")
    assert not any(e["type"] == "user" for e in app.s.events)
    page.click("#nofit button:has-text('Send anyway')")
    page.wait_for_selector(".msg.user, .user")
    # R621
    page.evaluate("queued = ['first', 'second']; paintQueue()")
    assert page.locator("#queue .q-item").count() == 2
    page.locator("#queue .qe").nth(1).click()
    page.fill("#queue textarea", "draft")
    page.evaluate("paintQueue()")
    assert page.input_value("#queue textarea") == "draft"
    page.click("#queue button:has-text('Cancel')")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    # R622
    assert page.evaluate("named('chat', 'Reply with just the word: pong')") == "Delete the chat \u201cReply with just the word: pong\u201d?"
    assert page.evaluate("named('note', '')") == "Delete this note?"
    assert not errors
    ctx.close()


def test_r618_the_new_chat_button_path_uses_defaults(app):
    a = _skill(app, "A", "ALPHA TEXT")
    call(app, "/api/skills", {"id": a, "default": True})
    assert call(app, "/api/command", {"name": "clear"})[0] == 200
    assert wait_for(lambda: _ids(app) == [a] and not app.s.busy)


def test_r621_send_now_stops_the_running_turn_and_keeps_the_others(app, monkeypatch):
    started = []

    def send(text, fe, images=None, **k):
        started.append(text)
        if text == "long":
            assert wait_for(lambda: app.s._stop, 5)
    monkeypatch.setattr(app.e, "send", send)
    for t in ("long", "one", "two"):
        assert call(app, "/api/send", {"text": t})[0] == 200
    assert wait_for(lambda: started == ["long"])
    assert call(app, "/api/queue/now", {"position": 2, "text": "two"})[0] == 200
    assert wait_for(lambda: started == ["long", "two", "one"] and not app.s.busy)


def test_r622_folder_dialog_names_the_folder(browser, app):
    call(app, "/api/folder/create", {"name": "Trips"})
    ctx = browser.new_context(viewport={"width": 1280, "height": 800})
    page = ctx.new_page()
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k');")
    page.goto(app.base + "/")
    page.wait_for_function("chatFolders.length === 1")
    page.evaluate("void deleteFolder(chatFolders[0].id)")
    page.wait_for_selector("text=Delete the folder \u201cTrips\u201d?")
    ctx.close()
