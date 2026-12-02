"""R632: Personal and Work notes switched on for a chat."""
import pytest

from tests.test_web import app, call, wait_for  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)


def _make(app, title, kind, text="body"):
    return call(app, "/api/notes/create", {"title": title, "text": text, "type": kind, "summary": "About " + title})[1]["id"]


def test_any_kind_can_be_on_but_only_skills_by_default(app):
    for kind in ("personal", "work", "skills"):
        nid = _make(app, kind, kind, "text of " + kind)
        assert call(app, "/api/skills", {"id": nid, "on": True})[0] == 200
        assert [x["id"] for x in app.s.skills()] == [nid]
        assert call(app, "/api/skills", {"id": nid, "default": True})[0] == (200 if kind == "skills" else 409)
        assert call(app, "/api/skills", {"id": nid, "on": False})[0] == 200
        assert app.s.skills() == []


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
def test_page(browser, app, w, h, mobile):
    s = _make(app, "Skilly", "skills")
    p, k = _make(app, "Pers", "personal"), _make(app, "Worky", "work")
    call(app, "/api/notes/create", {"title": "Blank", "text": "", "type": "personal"})
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    page.goto(app.base + "/")
    assert wait_for(lambda: any(e["type"] == "reset" for e in app.s.events))
    page.click("#cnotes-btn")
    assert sorted(x.split("\n")[0] for x in page.locator("#cnotes-list .skill").all_inner_texts()) == ["Pers", "Worky"]
    page.wait_for_selector("#cnotes-list .sum:has-text('About Pers')")
    page.locator("#cnotes-list .skill:has-text('Pers') input").check()
    page.wait_for_selector("#cnotes-n:has-text('1')")
    assert page.locator("#skills-n").is_hidden() and [x["id"] for x in app.s.skills()] == [p]
    page.click("#skills-btn")
    assert page.is_visible("#skills-list") and not page.is_visible("#cnotes-list")
    page.wait_for_selector("#skills-list .sum:has-text('About Skilly')")
    assert page.locator("#skills-list .skill").count() == 1
    page.click("#cnotes-btn")
    page.click("#cnotes-list button[aria-label='Read Worky']")
    page.wait_for_selector("#more-body .skilltext:has-text('body')")
    assert page.locator("#more-body .mrow:has-text('On in new chats')").count() == 0
    page.locator("#more-body .mrow:has-text('On in this chat') input").check()
    page.click("#more-back")
    page.wait_for_selector("#cnotes-list:not([hidden])")
    page.wait_for_selector("#cnotes-n:has-text('2')")
    call(app, "/api/notes/delete", {"id": p})
    page.keyboard.press("Escape")
    page.click("#cnotes-btn")
    page.locator("#cnotes-list .skill:has-text('deleted') input").uncheck()
    assert wait_for(lambda: [x["id"] for x in app.s.skills()] == [k])
    page.keyboard.press("Escape")
    page.evaluate("document.getElementById('mic').hidden = false")
    fits = """(() => { const b = [...document.querySelectorAll('.crow button, .crow #model')].filter(x => x.offsetParent).map(x => x.getBoundingClientRect());
        const f = document.getElementById('send').getBoundingClientRect();
        return b.every((x, i) => x.left >= f.left && x.right <= f.right && (!i || x.left >= b[i-1].right - 1)); })()"""
    assert page.evaluate(fits)
    page.evaluate("document.getElementById('stop').hidden = false")
    assert page.evaluate(fits)
    assert not errors, errors
    ctx.close()
