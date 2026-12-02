"""R633: a new note left empty is deleted."""
import pytest

from aurora.web import notes
from tests.test_web import app, call, wait_for  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)


def test_if_empty_keeps_a_written_note(app):
    for body in ({"title": "t", "text": ""}, {"title": "", "text": "x"}, {"title": "", "text": "", "summary": "s"}):
        nid = call(app, "/api/notes/create", body)[1]["id"]
        assert call(app, "/api/notes/delete", {"id": nid, "if_empty": True})[0] == 400 and notes.get(nid)
        assert call(app, "/api/notes/delete", {"id": nid})[0] == 200
    nid = call(app, "/api/notes/create", {"title": "", "text": " "})[1]["id"]
    assert call(app, "/api/notes/delete", {"id": nid, "if_empty": True})[0] == 200 and notes.get(nid) is None


def reload(page):
    page.reload()
    page.wait_for_function("document.getElementById('notes').open && !document.getElementById('note-edit').hidden")
    page.wait_for_timeout(500)
    page.evaluate("closePanel()")


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
@pytest.mark.parametrize("how", ["back", "other", "new", "close", "esc", "reload", "typed"])
def test_page(browser, app, w, h, mobile, how):
    if mobile and how in ("other", "new") or not mobile and how == "back":
        pytest.skip("the phone shows one note at a time; only the phone has Back")
    keep = call(app, "/api/notes/create", {"title": "Keep", "text": "x"})[1]["id"]
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    page.goto(app.base + "/")
    assert wait_for(lambda: any(e["type"] == "reset" for e in app.s.events))
    page.evaluate("document.getElementById('notes-btn').onclick()")
    page.wait_for_selector("#note-list .n:has-text('Keep')")
    page.wait_for_timeout(300)
    page.evaluate("document.getElementById('note-new').click()")
    ids = lambda: {n["id"] for n in notes.listing()}
    assert wait_for(lambda: len(ids()) == 2)
    page.wait_for_function("document.activeElement.id === 'note-title' && !document.getElementById('note-title').value")
    page.wait_for_timeout(300)
    first = ids() - {keep}
    if how == "typed":
        page.fill("#note-title", "Mine")
        page.evaluate("closePanel()")
        page.wait_for_timeout(800)
        assert ids() == first | {keep}
    elif how == "new":
        page.evaluate("document.getElementById('note-new').click()")
        assert wait_for(lambda: len(ids()) == 2 and not first & ids())
    else:
        {"back": lambda: page.click("#note-back"), "other": lambda: page.click("#note-list .n:has-text('Keep')"),
         "close": lambda: page.evaluate("closePanel()"),
         "esc": lambda: page.evaluate("document.getElementById('notes').dispatchEvent(new Event('cancel', {cancelable: true}))"), "reload": lambda: reload(page)}[how]()
        assert wait_for(lambda: ids() == {keep})
        if how == "other":
            page.wait_for_function("document.querySelectorAll('#note-list .n').length === 1 && document.getElementById('note-title').value === 'Keep'")
            assert page.locator("#note-list .n[aria-current]").count() == 1
    assert not errors, errors
    ctx.close()
