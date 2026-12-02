"""R637: moving chats to folders in the sidebar: drag, the Move to folder menu, Undo. Playwright."""
import pytest

from aurora import service
from aurora import folders
from tests.test_web import app, call, wait_for  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)


def _chats(n=3):
    out = []
    for i in range(n):
        s = service.new_session()
        s.log("user", text=f"chat {i}")
        s.log("assistant", text="ok")
        out.append(s.id)
    return out


def _where(sid):
    return next((f["id"] for f in folders.view()["folders"] if sid in f["chats"]), None)


def _open(browser, app, w=1280, h=800, mobile=False):  # noqa: F811
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    page = ctx.new_page()
    page.errors = []
    page.on("pageerror", lambda e: page.errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    page.goto(app.base + "/")
    if mobile:
        page.click("#sb-toggle")
    page.wait_for_selector("[data-chat]")
    last = None                       # the list is drawn more than once at startup: wait until it is still
    while last != (last := page.evaluate("JSON.stringify([...document.querySelectorAll('[data-chat]')].map(r => [r.dataset.chat, r.className]))")):
        page.wait_for_timeout(700)
    return ctx, page


def _hold(page, sid):
    b = page.locator(f"[data-chat='{sid}']").bounding_box()
    page.mouse.move(b["x"] + 40, b["y"] + 15)
    page.mouse.down()
    page.mouse.move(b["x"] + 46, b["y"] + 24, steps=4)
    page.wait_for_selector("#dropbar")


def _to(page, sel):
    b = page.locator(sel).bounding_box()
    page.mouse.move(b["x"] + b["width"] / 2, b["y"] + min(b["height"] / 2, 20), steps=6)
    for i in (1, 2, 3):            # the browser sends dragenter first, dragover only on the next move
        page.mouse.move(b["x"] + b["width"] / 2 + i, b["y"] + min(b["height"] / 2, 20))


def test_drag_in_out_undo_and_new_folder(browser, app):  # noqa: F811
    a, *_ = _chats()
    fid = folders.create("Box")[0]
    folders.set_open(fid, False)
    ctx, page = _open(browser, app)
    _hold(page, a)
    assert page.locator("#dropbar [data-drop='out']").count() == 0      # it is in no folder
    _to(page, f"[data-folder='{fid}'] .fh")
    page.wait_for_selector(f"[data-folder='{fid}'].open .nochats")        # a closed folder opens under it
    page.evaluate("chatList()")                                           # a refresh meanwhile does not end the drag
    assert page.locator("#dropbar").count() == 1
    page.mouse.up()
    assert wait_for(lambda: _where(a) == fid)
    page.wait_for_selector(f"[data-folder='{fid}'] [data-chat='{a}']")
    page.click("#side-toast:has-text('Moved to Box') button")
    assert wait_for(lambda: _where(a) is None)
    page.wait_for_selector("#side-toast:has-text('Moved back')")
    folders.move(a, fid)
    page.evaluate("chatList()")
    page.wait_for_selector(f"[data-folder='{fid}'] [data-chat='{a}']")
    _hold(page, a)
    _to(page, "#dropbar [data-drop='out']")
    page.mouse.up()
    assert wait_for(lambda: _where(a) is None)
    page.wait_for_selector(f"#sessions > [data-chat='{a}']")
    _hold(page, a)
    _to(page, "#dropbar [data-drop='new']")
    page.mouse.up()
    page.wait_for_selector(".fold form.nm input")
    page.keyboard.type("Trips")
    page.keyboard.press("Enter")
    assert wait_for(lambda: any(f["name"] == "Trips" and a in f["chats"] for f in folders.view()["folders"]))
    _hold(page, a)
    _to(page, "#text")
    page.mouse.up()
    page.wait_for_selector("#dropbar", state="detached")
    assert page.input_value("#text") == "" and page.locator("#drag-ghost, .dragging, .over").count() == 0
    assert not page.errors, page.errors
    ctx.close()


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
def test_move_menu(browser, app, w, h, mobile):  # noqa: F811
    a, *_ = _chats()
    fid = folders.create("Box")[0]
    ctx, page = _open(browser, app, w, h, mobile)
    row = page.locator(f"[data-chat='{a}']")
    if mobile:
        row.locator(".cm").click()
    else:
        row.hover()
    row.locator(".cf").click()
    page.wait_for_selector("#move-menu")
    b = page.locator("#move-menu").bounding_box()
    assert b["x"] >= 0 and b["x"] + b["width"] <= w and b["y"] >= 0 and b["y"] + b["height"] <= h
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Escape")
    page.wait_for_selector("#move-menu", state="detached")
    if not mobile:
        assert page.evaluate("document.activeElement.classList.contains('cf')")
    row.locator(".cf").click()
    page.click("#move-menu button:has-text('Box')")
    assert wait_for(lambda: _where(a) == fid)
    assert not page.errors, page.errors
    ctx.close()


def test_approval_shows_nested_arguments(browser, app):  # noqa: F811
    _chats(1)
    ctx, page = _open(browser, app)
    page.evaluate("showApproval({approval: 1, tool: 'mcp_x', args: {q: {cmd: 'rm x'}}, t: Date.now() / 1000})")
    assert "rm x" in page.inner_text("#ap-args") and "[object" not in page.inner_text("#ap-args")
    ctx.close()
