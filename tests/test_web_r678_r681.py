"""R678-R681: fixes from the second, deeper UI/UX review of the web page."""
import pytest

from tests.test_web import app, call, types, wait_for  # noqa: F401
from tests.test_web_mobile import browser  # noqa: F401
from tests.test_web_r675_r677 import _say, ui  # noqa: F401

LONG = "\n\n".join(f"Paragraph {i} of a long reply that fills the screen." for i in range(40))


class Fails:
    """A provider whose request fails with a long, technical error."""
    def __new__(cls, text):
        from tests.test_web import FakeProvider

        class P(FakeProvider):
            def turn(self, *a, **k):
                raise RuntimeError(text)
        return P([])


MIXED = ("## Steps\n\n" + "".join(f"- step {i}\n" for i in range(8)) + "\n| file | size |\n|---|---|\n" + "| a.txt | 1 |\n" * 6
         + "\n```sh\n" + "make all\n" * 12 + "```\n\nThat is all.")
RAW = 'HTTP 500 from http://127.0.0.1:1/v1/chat/completions: {"error": {"message": "the model ran out of memory", "type": "server_error", "code": 500}}'
AT_END = "(() => { const l = document.getElementById('log'); return l.scrollHeight - l.scrollTop - l.clientHeight; })()"
FOCUS = "document.activeElement.id || document.activeElement.className"


@pytest.mark.parametrize("width,height,touch", [(1280, 800, False), (390, 844, True)])
def test_r678_a_chat_opens_at_its_end(ui, app, width, height, touch):  # noqa: F811
    for text in ("one", "two", "three"):                               # what is added under a reply is what was hidden
        _say(app, text, reply=MIXED)
    page = ui(width, height, touch)
    page.wait_for_selector("#log .msg.md table >> nth=2")
    page.wait_for_timeout(600)
    assert page.evaluate(AT_END) <= 2
    assert page.is_hidden("#jump")


def test_r678_an_error_is_seen_over_a_panel(ui, app):  # noqa: F811
    page = ui()
    page.click("#settings-btn")
    page.wait_for_selector("#settings.panel")
    page.evaluate("note('could not do that', true)")
    page.wait_for_selector("#err-toast", state="visible")
    box = page.locator("#err-toast").bounding_box()
    assert box["y"] + box["height"] <= 800 and page.inner_text("#err-toast") == "could not do that"
    page.click("#err-toast")
    page.wait_for_selector("#err-toast", state="hidden")


def test_r678_an_error_in_view_needs_no_second_copy(ui, app):  # noqa: F811
    page = ui()
    page.evaluate("note('could not do that', true)")
    page.wait_for_timeout(300)
    assert page.locator("#err-toast").count() == 0 or page.is_hidden("#err-toast")


def test_r678_a_failed_note_action_says_so(ui, app):  # noqa: F811
    page = ui()
    page.click("#notes-btn")
    page.wait_for_selector("#notes.panel")
    page.route("**/api/notes/create", lambda r: r.fulfill(status=500, content_type="application/json", body='{"error": "disk is full"}'))
    page.click("#note-new")
    page.wait_for_function("[...document.querySelectorAll('#err-toast, #note-state, #note-toast')].some(e => e.getClientRects().length && e.textContent.includes('disk is full'))")


def test_r678_a_model_error_is_one_sentence_with_the_details_folded(ui, app):  # noqa: F811
    app.state["prov"] = Fails(RAW)
    page = ui()
    page.fill("#text", "hello")
    page.click("#go")
    page.wait_for_selector("#log .note.err details")
    shown = page.inner_text("#log .note.err")
    assert "the model ran out of memory" in shown and "HTTP 500" in shown and "{" not in shown
    page.click("#log .note.err summary")
    assert '"server_error"' in page.inner_text("#log .note.err pre")


def test_r678_an_old_error_does_not_pop_up_again(ui, app):  # noqa: F811
    app.state["prov"] = Fails(RAW)
    assert call(app, "/api/send", {"text": "hello"})[0] == 200
    assert wait_for(lambda: "done" in types(app))
    for i in range(3):                                                   # the error is now far above the end
        _say(app, f"turn {i}", reply=LONG)
    page = ui()
    page.wait_for_selector("#log .note.err", state="attached")
    page.wait_for_timeout(600)
    assert page.locator("#err-toast:visible").count() == 0


@pytest.mark.parametrize("button,dialog,close", [(".cx", "#confirm", "#cf-no"), (".cd", "#export", "#ex-no"), (".cs", "#confirm", "#cf-yes")])
def test_r679_closing_a_box_gives_the_focus_back(ui, app, button, dialog, close):  # noqa: F811
    _say(app, "keep my place")
    page = ui()
    page.focus("#sessions .chat >> nth=0")
    page.focus(f"#sessions .chat {button} >> nth=0")
    page.keyboard.press("Enter")
    page.wait_for_selector(dialog + "[open]")
    page.click(close)
    page.wait_for_function(f"document.activeElement.classList.contains('{button[1:]}')")


def test_r679_after_a_rename_and_a_delete_the_focus_stays_in_the_list(ui, app):  # noqa: F811
    _say(app, "keep my place")
    page = ui()
    page.focus("#sessions .chat >> nth=0")
    page.focus("#sessions .chat .cr >> nth=0")
    page.keyboard.press("Enter")
    page.keyboard.type("a new name")
    page.keyboard.press("Enter")
    page.wait_for_function("document.activeElement.classList.contains('cr')")
    page.focus("#sessions .chat .cx >> nth=0")
    page.keyboard.press("Enter")
    page.click("#cf-yes")
    page.wait_for_function("document.activeElement !== document.body")


@pytest.mark.parametrize("opener,panel", [("#settings-btn", "#settings"), ("#notes-btn", "#notes"), ("#files-btn", "#files")])
def test_r679_a_panel_takes_the_focus_and_gives_it_back(ui, app, opener, panel):  # noqa: F811
    page = ui()
    page.focus(opener)
    page.keyboard.press("Enter")
    page.wait_for_selector(panel + ".panel")
    assert page.evaluate(f"document.querySelector('{panel}').contains(document.activeElement)")
    assert page.evaluate("!['INPUT','TEXTAREA'].includes(document.activeElement.tagName)")
    page.keyboard.press("Escape")
    page.wait_for_function(f"!document.querySelector('{panel}.panel')")
    page.wait_for_function("document.activeElement !== document.body")


def _open(page):
    return page.evaluate("[!document.body.classList.contains('sb-closed'), document.body.dataset.panel || '', location.pathname]")


def test_r679_back_closes_the_drawer_and_stays_in_the_app(ui, app):  # noqa: F811
    _say(app, "hello")
    page = ui(390, 844, True)
    page.click("#sb-toggle")
    page.wait_for_function("history.state && history.state.layer")
    page.go_back()
    page.wait_for_function("document.body.classList.contains('sb-closed')")
    assert page.url.startswith(app.base)


@pytest.mark.parametrize("opener,panel", [("#settings-btn", "#settings"), ("#notes-btn", "#notes"), ("#files-btn", "#files")])
def test_r679_back_closes_a_panel(ui, app, opener, panel):  # noqa: F811
    _say(app, "hello")
    page = ui(390, 844, True)
    page.click("#sb-toggle")
    page.click(opener)
    page.wait_for_selector(panel + ".panel")
    page.wait_for_function("history.state && history.state.layer")
    page.go_back()
    page.wait_for_function(f"!document.querySelector('{panel}.panel')")
    assert page.url.startswith(app.base) and _open(page)[:2] == [False, ""]


def test_r679_back_leaves_a_note_before_the_notes(ui, app):  # noqa: F811
    assert call(app, "/api/notes/create", {"title": "n", "text": "body", "type": "personal"})[0] == 200
    page = ui(390, 844, True)
    page.click("#sb-toggle")
    page.click("#notes-btn")
    page.click("#note-list .n >> nth=0")
    page.wait_for_selector("#nshell.editing")
    page.wait_for_function("history.state && history.state.layer")
    page.go_back()
    page.wait_for_function("!document.getElementById('nshell').classList.contains('editing')")
    assert page.is_visible("#notes.panel")
    page.wait_for_function("history.state && history.state.layer")
    page.go_back()
    page.wait_for_function("!document.querySelector('#notes.panel')")


def test_r679_closing_by_hand_leaves_no_spare_back_step(ui, app):  # noqa: F811
    _say(app, "hello")
    page = ui(390, 844, True)
    page.click("#sb-toggle")
    page.click("#settings-btn")
    page.wait_for_selector("#settings.panel")
    page.keyboard.press("Escape")
    page.wait_for_function("!(history.state && history.state.layer)")


@pytest.mark.parametrize("width,height", [(844, 390), (390, 600)])
def test_r680_a_short_sidebar_scrolls_as_a_whole(ui, app, width, height):  # noqa: F811
    _say(app, "hello")
    page = ui(width, height, True)
    if width <= 768 or page.evaluate("document.body.classList.contains('sb-closed')"):
        page.click("#sb-toggle")
    page.locator("#sessions .chat").first.scroll_into_view_if_needed()
    page.wait_for_function("""(() => { const r = document.querySelector('#sessions .chat').getBoundingClientRect(),
        s = document.getElementById('side').getBoundingClientRect(); return r.height > 30 && r.top >= s.top && r.bottom <= s.bottom + 1; })()""")
    assert page.evaluate("document.getElementById('sessions').scrollHeight <= document.getElementById('sessions').clientHeight + 1")


@pytest.mark.parametrize("width,height,touch", [(844, 390, True), (900, 700, False), (320, 568, True)])
def test_r680_every_note_button_is_on_screen(ui, app, width, height, touch):  # noqa: F811
    assert call(app, "/api/notes/create", {"title": "n", "text": "body", "type": "personal"})[0] == 200
    page = ui(width, height, touch)
    if page.evaluate("document.body.classList.contains('sb-closed')"):
        page.click("#sb-toggle")
    page.locator("#notes-btn").click()
    page.click("#note-list .n >> nth=0")
    page.wait_for_selector("#note-del", state="visible")
    for i in ("#note-copy", "#note-del"):
        b = page.locator(i).bounding_box()
        assert b["x"] >= 0 and b["x"] + b["width"] <= width, (i, b)


def test_r680_the_old_page_fits_a_small_phone(ui, app):  # noqa: F811
    page = ui(320, 568, True, url="/v1")
    assert page.locator("#text").bounding_box()["width"] >= 280
    assert page.locator("header").bounding_box()["height"] <= 80
    assert page.evaluate("document.documentElement.scrollWidth <= 320")


def test_r681_only_a_delete_button_is_red(ui, app):  # noqa: F811
    page = ui()
    for yes, cls in (("Delete", "danger"), ("Discard", "danger"), ("Compact", "primary")):
        page.evaluate(f"void askConfirm('t', 'x', '{yes}')")
        assert page.get_attribute("#cf-yes", "class") == "btn " + cls
        page.click("#cf-no")
    page.evaluate("void askChoice('t', 'x', 'Done', 'Stop')")
    assert page.get_attribute("#cf-yes", "class") == "btn primary"


def test_r681_a_shared_chat_title_takes_two_lines_at_most(ui, app):  # noqa: F811
    _say(app, "please explain in great detail " * 20)
    sid = call(app, "/api/sessions")[1]["sessions"][0]["id"]
    path = call(app, "/api/share", {"id": sid})[1]["path"]
    page = ui(320, 568, True)
    page.goto(app.base + path)
    assert page.eval_on_selector("h1", "e => e.offsetHeight <= 2 * parseFloat(getComputedStyle(e).lineHeight) + 2")


def test_r681_the_working_state_is_written_once(ui, app):  # noqa: F811
    page = ui()
    page.wait_for_timeout(800)                                           # the page has finished joining the session
    page.evaluate("live('writing…')")
    assert page.is_visible("#live-line") and page.is_hidden("header #status")
    page.click("#settings-btn")
    page.wait_for_selector("#settings.panel")
    assert page.is_visible("header #status")
    page.evaluate("live('')")


def test_r681_small_targets_are_at_least_44_on_a_phone(ui, app):  # noqa: F811
    _say(app, "list", reply=LONG + "\n\n- [ ] a task")
    assert call(app, "/api/notes/create", {"title": "n", "text": "- [ ] one", "type": "personal"})[0] == 200
    page = ui(390, 844, True)
    assert page.locator("#text").bounding_box()["height"] >= 44
    page.evaluate("document.getElementById('log').scrollTop = 0")
    page.wait_for_selector("#jump", state="visible")
    assert min(page.locator("#jump").bounding_box()[k] for k in ("width", "height")) >= 44
    page.click("#sb-toggle")
    page.click("#sessions .chat .cm")
    assert min(page.locator("#sessions .chat.open .cx").bounding_box()[k] for k in ("width", "height")) >= 44
    page.click("#notes-btn")
    page.click("#note-list .n >> nth=0")
    page.wait_for_selector("#note-view li.task .tick")
    tick = page.locator("#note-view li.task .tick")
    assert min(tick.bounding_box()[k] for k in ("width", "height")) >= 44
    assert page.locator("#note-summary").bounding_box()["height"] >= 44
    tick.click(position={"x": 3, "y": 3})
    page.wait_for_function("document.querySelector('#note-view li.task input').checked")


def test_r681_the_context_is_written_one_way_and_no_price_button_for_local(ui, app):  # noqa: F811
    _say(app, "hello")
    page = ui()
    page.click("#settings-btn")
    page.wait_for_selector("#settings.panel")
    page.wait_for_timeout(500)
    page.evaluate("ctx({used: 5520, limit: 128000})")
    assert page.inner_text("#ctx-detail") == "5.5k of 128k tokens"
    page.click("#usage-btn")
    page.wait_for_selector("#view[open]")
    assert "5.5k of 128k tokens" in page.inner_text("#view-body")
    page.wait_for_timeout(300)
    assert page.locator("#usage-prices").count() == 0


def test_r681_the_bigger_row_buttons_stay_inside_their_row(ui, app):  # noqa: F811
    from tests.test_web import wait_for  # noqa: F401
    for i in range(14):                                                  # more chats than the list can show at once
        call(app, "/api/command", {"name": "clear"})
        _say(app, f"chat number {i}")
    page = ui(390, 844, True)
    page.click("#sb-toggle")
    page.click("#sessions .chat .cm >> nth=0")
    row = page.locator("#sessions .chat.open").bounding_box()
    for c in (".cf", ".cs", ".cd", ".cr", ".cx"):
        b = page.locator("#sessions .chat.open " + c).bounding_box()
        assert b["y"] + b["height"] <= row["y"] + row["height"] + 1 and b["x"] >= row["x"] - 1, (c, b, row)
    page.click("#sessions .chat.open .cx")
    page.wait_for_selector("#confirm[open]")
