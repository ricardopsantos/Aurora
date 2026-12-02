"""R665-R668: a retried prompt stays gone, the note editor keeps what was typed, a long chat reconnects whole,
and the share dialog keeps the link by default."""
import pytest

from aurora import session as sessions
from aurora.web import core, export
from tests.test_web import app, call  # noqa: F401
from tests.test_web_mobile import browser  # noqa: F401
from tests.test_web_r645_r652 import _page


def _log(app, *recs):  # noqa: F811
    s = sessions.Session()
    for ev, text in recs:
        s.log(ev, **({"text": text} if text else {}))
    return s.id


RETRIED = (("user", "secret plan"), ("assistant", "noted secret"), ("web_retry", ""), ("user", "clean plan"), ("assistant", "ok"))


def test_r665_resume_forgets_what_a_retry_replaced(app):  # noqa: F811
    sid = _log(app, ("user", "first"), ("assistant", "one"), *RETRIED)
    assert app.e.resume_from(sid) == 2
    assert [m["content"] for m in app.e.messages] == ["first", "one", "clean plan", "ok"]


def test_r665_resume_after_retrying_a_failed_turn(app):  # noqa: F811
    sid = _log(app, ("user", "first"), ("user", "second"), ("web_retry", ""), ("user", "third"), ("assistant", "ok"))
    app.e.resume_from(sid)
    assert [m["content"] for m in app.e.messages] == ["first\n\nthird", "ok"]


@pytest.mark.parametrize("level", ["brief", "full"])
def test_r665_a_shared_or_downloaded_chat_leaves_the_retried_prompt_out(app, level):  # noqa: F811
    page = export.render(_log(app, *RETRIED), level)
    assert "secret" not in page and "clean plan" in page and "1 prompt<" in page and "<h1>clean plan</h1>" in page


def test_r667_a_page_that_missed_trimmed_events_starts_again(app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(core, "MAX_EVENTS", 80)
    app.s.emit("user", text="start")
    seen = app.s.emit("text", text="a")
    for i in range(200):
        if i % 20 == 0:
            app.s.emit("user", text=f"q{i}")
        app.s.emit("text", text="x")
    got = app.s.wait_events(seen, 0, app.s.boot)
    assert [e["type"] for e in got[:3]] == ["restart", "notify", "user"] and got[1]["text"] == core.TRIMMED
    fresh = app.s.wait_events(0, 0)
    assert fresh[0]["text"] == core.TRIMMED and fresh[1]["type"] == "user"
    near = app.s.events[-3]["id"]
    assert [e["id"] for e in app.s.wait_events(near, 0, app.s.boot)] == [near + 1, near + 2]


def _notes(page):
    page.click("#notes-btn")
    page.wait_for_selector("#note-list")


def test_r666_typing_while_another_note_loads_is_kept(browser, app):  # noqa: F811
    a = call(app, "/api/notes/create", {"title": "A", "text": ""})[1]["id"]
    b = call(app, "/api/notes/create", {"title": "B", "text": "bee"})[1]["id"]
    ctx, page, _ = _page(browser, app, {}, (1280, 800))
    _notes(page)
    page.click(f"#note-list [data-id='{a}']")
    page.wait_for_function("document.getElementById('note-title').value === 'A' && !document.getElementById('note-text').hidden")
    held = []
    page.route(f"**/api/notes/{b}", lambda r: held.append(r))
    page.click(f"#note-list [data-id='{b}']")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(20)
    page.fill("#note-text", "typed meanwhile")
    held[0].continue_()
    page.wait_for_function("document.getElementById('note-title').value === 'B'")
    assert call(app, f"/api/notes/{a}")[1]["text"] == "typed meanwhile"
    assert call(app, f"/api/notes/{b}")[1]["text"] == "bee"
    ctx.close()


def test_r666_a_note_deleted_during_a_save_stays_deleted(browser, app):  # noqa: F811
    a = call(app, "/api/notes/create", {"title": "A", "text": ""})[1]["id"]
    ctx, page, _ = _page(browser, app, {}, (1280, 800))
    _notes(page)
    page.wait_for_function("document.getElementById('note-title').value === 'A'")
    held = []
    page.route("**/api/notes/save", lambda r: held.append(r))
    page.fill("#note-text", "words")
    for _ in range(100):
        if held:
            break
        page.wait_for_timeout(20)
    deletes = []
    page.on("request", lambda q: deletes.append(q) if q.url.endswith("/api/notes/delete") else None)
    page.click("#note-del")
    page.click("#cf-yes")
    page.wait_for_timeout(300)
    assert not deletes          # it waits: a save refused as "no such note" while it runs made the note again
    held[0].continue_()
    page.wait_for_timeout(700)
    assert deletes and call(app, "/api/notes")[1]["notes"] == [] and a
    ctx.close()


def test_r668_the_share_dialog_keeps_the_link_by_default(browser, app):  # noqa: F811
    sid = _log(app, ("user", "hello there"), ("assistant", "hi"))
    ctx, page, _ = _page(browser, app, {}, (1280, 800))
    page.evaluate("sid => { shareChat(sid); }", sid)
    page.wait_for_selector("#confirm[open]")
    said = page.inner_text("#confirm")
    assert "as it is now, until" in said and "/shared/" in said
    assert page.inner_text("#cf-yes") == "Done" and page.inner_text("#cf-no") == "Stop sharing"
    page.keyboard.press("Enter")
    page.wait_for_selector("#confirm", state="hidden")
    path = said[said.index("/shared/"):].split()[0]
    assert page.request.get(app.base + path).status == 200
    page.evaluate("sid => { shareChat(sid); }", sid)
    page.wait_for_selector("#confirm[open]")
    page.click("#cf-no")
    page.wait_for_timeout(300)
    assert page.request.get(app.base + path).status == 404
    ctx.close()
