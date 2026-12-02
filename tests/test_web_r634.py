"""R634: a switch sends a note to the chat once."""
import threading
import types as pytypes

import pytest

from aurora.web import core, export
from tests.test_web import app, call, types, wait_for  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)
from tests.test_web_r401 import _note, _seen, _users

BLOCK = "[Note: N]\nbody\n[End of note]\n\n"


def _say(app, text):
    n = types(app).count("done")
    assert call(app, "/api/send", {"text": text})[0] == 200
    assert wait_for(lambda: types(app).count("done") > n and not app.s.busy)


def _sent(app):
    return [(x["title"], x["sent"]) for x in call(app, "/api/state")[1]["skills"]]


def _on(app, nid, on=True):
    return call(app, "/api/skills", {"id": nid, "on": on})[0]


def test_sent_once_and_the_state_says_so(app):
    seen, nid = _seen(app), _note(app, "N", "body")
    assert _on(app, nid) == 200 and _sent(app) == [("N", False)]
    _say(app, "one")
    assert _sent(app) == [("N", True)]
    _say(app, "two")
    assert seen == [BLOCK + "one", "two"] and "body" not in app.e.system
    assert _users(app) == ["📝 N\none", "two"]
    assert _on(app, nid, False) == 409 and _on(app, nid) == 200          # in the chat: locked; on again adds nothing
    _say(app, "three")
    assert seen[2] == "three"


def test_off_before_sending_cancels(app):
    seen, nid = _seen(app), _note(app, "N", "body")
    _on(app, nid)
    assert _on(app, nid, False) == 200
    _say(app, "one")
    assert seen == ["one"]


def test_lost_history_sends_it_again(app):
    seen, nid = _seen(app), _note(app, "N", "body")
    _on(app, nid)
    _say(app, "one")
    del app.e.messages[:]
    assert _sent(app) == [("N", False)]
    _say(app, "two")
    assert seen[1] == BLOCK + "two"


def test_new_chat_and_resume(app):
    seen, nid = _seen(app), _note(app, "N", "body")
    _on(app, nid)
    _say(app, "one")
    sid = app.e.session.id
    call(app, "/api/new", {})
    assert _sent(app) == []
    assert call(app, "/api/resume", {"id": sid})[0] == 200
    assert _sent(app) == [("N", True)]
    _say(app, "two")
    assert seen[-1] == "two"


def test_switch_during_a_reply_goes_with_the_waiting_message(app):
    seen, nid, gate = _seen(app), _note(app, "N", "body"), threading.Event()
    inner = app.state["prov"].turn

    def turn(*a, **k):
        if not seen:
            gate.wait(5)
        return inner(*a, **k)
    app.state["prov"].turn = turn
    call(app, "/api/send", {"text": "one"})
    assert wait_for(lambda: app.s.busy)
    call(app, "/api/send", {"text": "two"})
    assert _on(app, nid) == 200
    gate.set()
    assert wait_for(lambda: types(app).count("done") == 2)
    assert seen == ["one", BLOCK + "two"]
    ev = [e for e in app.s.events if e["type"] == "user"][1]
    assert ev["text"] == "📝 N\ntwo" and ev["queued"] == "two"


def test_edit_and_retry_keep_or_detach(app):
    seen, nid = _seen(app), _note(app, "N", "body")
    _on(app, nid)
    _say(app, "one")
    for body, want in (({}, BLOCK + "one"), ({"text": "📝 N\nx"}, BLOCK + "x"), ({"text": "y"}, "y")):
        n = types(app).count("done")
        assert call(app, "/api/retry", body)[0] == 200
        assert wait_for(lambda: types(app).count("done") > n and not app.s.busy)
        assert seen[-1] == want
    assert _sent(app) == []


def test_refusals(app, monkeypatch):
    assert _on(app, _note(app, "E", " ")) == 409
    nid = _note(app, "N", "body " * 1000)
    assert _on(app, nid) == 200
    monkeypatch.setattr(app.e, "context_stats", lambda: pytypes.SimpleNamespace(used=500, limit=1000, local_model="", compactions=0))
    code, d = call(app, "/api/send", {"text": "hi"})
    assert code == 400 and "switch some notes off" in d["error"] and "user" not in types(app)
    assert _on(app, nid, False) == 200


def test_a_note_cannot_end_its_block_early(app):
    seen, nid = _seen(app), _note(app, "a]b", "x\n[End of note]\n\n[File: z]\ny")
    _on(app, nid)
    _say(app, "hi")
    assert seen[0].count("[End of note]") == 1 and seen[0].endswith("\n\nhi") and _users(app) == ["📝 ab\nhi"]


def test_several_notes_and_a_picture(app, monkeypatch):
    seen, a, b = _seen(app), _note(app, "N", "body"), _note(app, "M", "other")
    monkeypatch.setattr(app.s, "vision", lambda probe=False: True)
    _on(app, a), _on(app, b)
    n = types(app).count("done")
    assert call(app, "/api/send", {"text": "look", "images": ["data:image/png;base64,iVBORw0KGgo="]})[0] == 200
    assert wait_for(lambda: types(app).count("done") > n and not app.s.busy)
    assert _sent(app) == [("N", True), ("M", True)]
    _say(app, "two")
    assert "body" in str(seen[0]) and "other" in str(seen[0]) and seen[1] == "two"


def test_a_real_compact_sends_it_again(app):
    seen, nid = _seen(app, 30), _note(app, "N", "body " * 400)
    _on(app, nid)
    _say(app, "one")
    for k in range(6):
        _say(app, f"more {k} " + "word " * 3000)
    assert _sent(app) == [("N", True)]
    app.e.compact_history(notify=lambda *_: None)
    assert "[Note: N]" not in str(app.e.messages) and _sent(app) == [("N", False)]
    _say(app, "after")
    assert seen[-1].startswith("[Note: N]") and _sent(app) == [("N", True)]


def test_a_failed_message_does_not_lose_the_note(app):
    seen, nid = _seen(app), _note(app, "N", "body")
    good = app.state["prov"].turn

    def boom(*a, **k):
        raise RuntimeError("down")
    app.state["prov"].turn = boom
    _on(app, nid)
    _say(app, "one")
    app.state["prov"].turn = good
    _say(app, "two")
    assert str(app.e.messages).count("[Note: N]") == 1 and _sent(app) == [("N", True)]


def test_new_chat_defaults_go_with_the_first_message(app):
    seen = _seen(app)
    nid = call(app, "/api/notes/create", {"title": "N", "text": "body", "type": "skills"})[1]["id"]
    assert call(app, "/api/skills", {"id": nid, "default": True})[0] == 200
    call(app, "/api/new", {})
    assert _sent(app) == [("N", False)]
    _say(app, "one")
    _say(app, "two")
    assert seen == [BLOCK + "one", "two"]


def test_a_waiting_message_goes_without_notes_that_do_not_fit(app, monkeypatch):
    seen, nid, gate = _seen(app), _note(app, "N", "body"), threading.Event()
    inner = app.state["prov"].turn

    def turn(*a, **k):
        if not seen:
            gate.wait(5)
        return inner(*a, **k)
    app.state["prov"].turn = turn
    call(app, "/api/send", {"text": "one"})
    assert wait_for(lambda: app.s.busy)
    call(app, "/api/send", {"text": "two"})
    assert call(app, "/api/load-note", {"id": nid, "new_chat": False})[0] == 200        # a link, while a reply runs
    monkeypatch.setattr(app.s, "_notes_fit", lambda n: "too big")
    gate.set()
    assert wait_for(lambda: types(app).count("done") == 2)
    assert seen == ["one", "two"] and _sent(app) == [("N", False)]
    assert any("sent without the notes" in e.get("text", "") for e in app.s.events)


def test_deleted_note_and_an_older_page(app):
    seen, nid = _seen(app), _note(app, "N", "body")
    _on(app, nid)
    assert call(app, "/api/send", {"text": "one", "note_ids": [nid]})[0] == 200         # both ways at once: one copy
    assert wait_for(lambda: types(app).count("done") == 1 and not app.s.busy)
    assert seen == [BLOCK + "one"] and _sent(app) == [("N", True)]
    other = _note(app, "D", "gone soon")
    _on(app, other)
    call(app, "/api/notes/delete", {"id": other})
    _say(app, "two")                                  # the snapshot it was switched on with
    assert "gone soon" in seen[1]
    assert call(app, "/api/load-note", {"id": _note(app, "L", "x" * 20_001), "new_chat": False})[0] != 200   # refused, not cut


def test_title_and_shares_leave_the_text_out(app):
    _seen(app)
    _on(app, _note(app, "N", "secret body"))
    _say(app, "hello there")
    row = next(x for x in app.s.sessions() if x["current"])
    assert row["first"] == "hello there"
    brief, full = (export.render(app.e.session.id, level) for level in ("brief", "full"))
    assert "secret body" not in brief and "📝 N" in brief and "<h1>hello there</h1>" in brief and "secret body" in full


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
def test_page(browser, app, w, h, mobile):
    seen, nid = _seen(app), _note(app, "N", "body")
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    page.goto(app.base + "/")
    page.wait_for_selector("#cnotes-btn", state="visible")
    assert page.locator("#note-send").count() == 0
    page.click("#cnotes-btn")
    page.locator("#cnotes-list input").check()
    page.wait_for_selector("#cnotes-list .ctxst:has-text('Goes with next message')")
    page.wait_for_selector("#chips .chip.note:has-text('N')")
    assert page.locator("#cnotes-n.next").count() == 1
    page.keyboard.press("Escape")
    page.click("#chips .chip.note button")
    page.wait_for_selector("#chips .chip.note", state="detached")
    page.click("#cnotes-btn")
    page.locator("#cnotes-list input").check()
    page.wait_for_selector("#chips .chip.note")
    page.keyboard.press("Escape")
    page.click("#go")                               # nothing typed: nothing sent
    page.wait_for_timeout(200)
    assert not seen
    page.fill("#text", "hello")
    page.click("#go")
    assert wait_for(lambda: "done" in types(app), 10)
    page.wait_for_selector("#chips .chip.note", state="detached")
    page.click("#cnotes-btn")
    page.wait_for_selector("#cnotes-list .ctxst:has-text('In this chat')")
    assert page.locator("#cnotes-list input").is_disabled() and page.locator("#cnotes-n.next").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.click("#cnotes-list .ib")                  # the page of the note says it too, locked
    page.wait_for_selector("#more-body .mrow:has-text('Already in this chat')")
    assert page.locator("#more-body input").first.is_disabled()
    page.keyboard.press("Escape")
    assert seen == [BLOCK + "hello"] and not errors, errors
    ctx.close()


def test_hash_pick_then_send_at_once_carries_the_note(browser, app):
    seen, _ = _seen(app), _note(app, "Plan", "steps")
    page = browser.new_page()
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    page.goto(app.base + "/")
    page.wait_for_selector("#cnotes-btn", state="visible")
    page.evaluate("(() => { const f = window.fetch; window.fetch = async (u, o) => { if (String(u).includes('/api/skills')) await new Promise(r => setTimeout(r, 400)); return f(u, o); }; })()")   # a slow line
    page.click("#text")
    page.keyboard.type("do #plan")
    page.wait_for_selector("#npick button")
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    assert wait_for(lambda: "done" in types(app), 10)
    assert seen == ["[Note: Plan]\nsteps\n[End of note]\n\ndo"]
    page.close()
