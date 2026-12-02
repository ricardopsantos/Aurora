"""R675-R677: fixes from the full UI/UX review of the web page."""
import json

import pytest

from aurora.providers import ToolCall, TurnResult
from tests.test_web import FakeProvider, app, call, types, wait_for  # noqa: F401
from tests.test_web_mobile import browser  # noqa: F401

TOKEN_JS = "localStorage.setItem('aurora_web_token', 't0k')"


class Says(FakeProvider):
    """A provider that streams its reply, so the page shows it."""
    def __init__(self, reply):
        super().__init__([TurnResult(text=reply, stop_reason="end")])

    def turn(self, model, messages, system, tools_, on_text, cancel):
        on_text(self.results[0].text)
        return self.results.pop(0)


@pytest.fixture
def ui(browser, app):  # noqa: F811
    opened, errors = [], []

    def make(width=1280, height=800, touch=False, url="/"):
        ctx = browser.new_context(viewport={"width": width, "height": height}, has_touch=touch, is_mobile=touch,
                                  service_workers="block")
        page = ctx.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.add_init_script(TOKEN_JS)
        page.goto(app.base + url)
        page.wait_for_function("document.querySelector('#model').textContent.trim().length > 0")
        opened.append(ctx)
        return page

    yield make
    for ctx in opened:
        ctx.close()
    assert not errors


def _say(app, text, reply="hi"):  # noqa: F811
    app.state["prov"] = Says(reply)
    before = types(app).count("done")
    assert call(app, "/api/send", {"text": text})[0] == 200
    assert wait_for(lambda: types(app).count("done") > before)


LONG = "please look at the **zebra** crossing near [the school](https://example.org/a) tomorrow morning"


def test_r675_search_leaves_the_chat_title_alone(ui, app):  # noqa: F811
    _say(app, "name of this chat", reply="Some words before it. " * 4 + LONG)
    page = ui()
    page.wait_for_function("document.getElementById('chat-title').textContent === 'name of this chat'")
    page.fill("#search", "zebra")
    page.wait_for_selector("#sessions .chat .chit")
    assert page.inner_text("#chat-title") == "name of this chat"
    assert page.inner_text("#sessions .chat .ct") == "name of this chat"
    page.fill("#search", "nothinghasthis")
    page.wait_for_selector("#sessions .empty")
    assert page.inner_text("#chat-title") == "name of this chat"


def test_r677_a_search_result_shows_a_clean_matching_line(ui, app):  # noqa: F811
    _say(app, "name of this chat", reply="Some words before it. " * 4 + LONG)
    page = ui()
    page.fill("#search", "zebra")
    line = page.inner_text("#sessions .chat .chit")
    assert "zebra" in line and line.startswith("…")
    assert not any(m in line for m in ("**", "](", "["))
    snip = call(app, "/api/search?q=zebra")[1]["sessions"][0]["snippet"]
    assert snip[1:].split()[0] in ("Some", "words", "before", "it.", "please", "look", "at", "the")   # whole word


def test_r675_model_menu_works_by_keyboard(ui):
    page = ui()
    page.focus("#model")
    page.keyboard.press("Enter")
    page.wait_for_function("document.activeElement.closest('#model-menu')")
    page.keyboard.press("ArrowDown")
    assert page.evaluate("!!document.activeElement.closest('#model-menu')")
    page.keyboard.press("Escape")
    assert page.query_selector("#model-menu") is None
    assert page.evaluate("document.activeElement.id") == "model"
    page.keyboard.press("Enter")
    page.wait_for_function("document.activeElement.closest('#model-menu')")
    page.keyboard.press("Tab")
    assert page.query_selector("#model-menu") is None and page.evaluate("document.activeElement.id") == "model"


def test_r675_commands_from_the_context_pill_give_focus_back_to_it(ui, app):  # noqa: F811
    _say(app, "hello")
    page = ui()
    page.focus("#ctx")
    page.keyboard.press("Enter")
    page.wait_for_selector("#more[open] .mstat")
    page.keyboard.press("Escape")
    page.wait_for_function("!document.getElementById('more').open")
    page.wait_for_function("document.activeElement.id === 'ctx'")


@pytest.mark.parametrize("width,height", [(390, 844), (320, 568)])
def test_r675_an_offline_message_is_in_view_and_its_status_whole(ui, app, width, height):  # noqa: F811
    _say(app, "hello", reply="line\n\n" * 60)
    page = ui(width, height, True)
    page.wait_for_selector("#log .msg.reply")
    page.evaluate("document.getElementById('log').scrollTop = 0; document.getElementById('log').dispatchEvent(new Event('scroll'))")
    page.context.set_offline(True)
    page.fill("#text", "hello offline")
    page.click("#go")
    page.wait_for_selector("#log .msg.pending")
    page.wait_for_function("""(() => { const r = document.querySelector('#log .msg.pending').getBoundingClientRect(),
        l = document.getElementById('log').getBoundingClientRect(); return r.bottom <= l.bottom + 2 && r.top >= l.top - 2; })()""")
    assert page.evaluate("(() => { const n = document.getElementById('net'); return n.scrollWidth <= n.clientWidth + 1; })()")
    assert page.evaluate("document.getElementById('model').getBoundingClientRect().width") > 60


def test_r676_a_wide_table_scrolls_and_keeps_words_whole(ui, app):  # noqa: F811
    cols = ["Hostname", "Capacity", "Lastbackup", "Condition", "Remarks"]
    table = "|" + "|".join(cols) + "|\n|" + "---|" * 5 + "\n|" + "|".join(["alphaserver"] * 5) + "|"
    _say(app, "table", reply=table)
    page = ui(320, 700, True)
    page.wait_for_selector("#log .msg.md table")
    lines = page.evaluate("""[...document.querySelectorAll('#log .msg.md th, #log .msg.md td')].map(c => {
        const r = document.createRange(); r.selectNodeContents(c); return r.getClientRects().length; })""")
    assert set(lines) == {1}
    assert page.evaluate("(() => { const t = document.querySelector('#log .msg.md table'); return t.scrollWidth > t.clientWidth; })()")


@pytest.mark.parametrize("width", [320, 390])
def test_r676_the_note_toolbar_is_one_row_and_a_long_title_wraps(ui, app, width):  # noqa: F811
    long = "Meeting notes with a rather long title that will not fit one line"
    assert call(app, "/api/notes/create", {"title": long, "text": "body", "type": "personal"})[0] == 200
    page = ui(width, 700, True)
    page.click("#sb-toggle")
    page.click("#notes-btn")
    page.click("#note-list .n >> nth=0")
    page.wait_for_selector("#note-title", state="visible")
    boxes = page.evaluate("""[...document.querySelectorAll('#note-edit .nhead > button, #note-edit .nhead > select')]
        .map(e => e.getBoundingClientRect()).filter(r => r.width).map(r => [r.top + r.height / 2, r.left, r.right])""")
    assert max(b[0] for b in boxes) - min(b[0] for b in boxes) < 8
    assert min(b[1] for b in boxes) >= 0 and max(b[2] for b in boxes) <= width
    assert page.evaluate("(() => { const t = document.getElementById('note-title'); return t.scrollHeight <= t.clientHeight + 1 && t.scrollWidth <= t.clientWidth + 1 && t.clientHeight > 30; })()")
    page.click("#note-mode")
    page.fill("#note-title", "two\nlines")
    assert page.input_value("#note-title") == "two lines"


def test_r676_a_short_phone_drawer_shows_chats(ui, app):  # noqa: F811
    for name in ("One", "Two"):
        assert call(app, "/api/folder/create", {"name": name})[0] == 200
    _say(app, "a chat to find")
    page = ui(320, 568, True)
    page.click("#sb-toggle")
    row = page.locator("#sessions .chat").first
    row.scroll_into_view_if_needed()
    page.wait_for_function("""(() => { const r = document.querySelector('#sessions .chat').getBoundingClientRect(),
        s = document.getElementById('side').getBoundingClientRect(); return r.height > 30 && r.top >= s.top && r.bottom <= s.bottom + 1; })()""")
    assert page.evaluate("document.getElementById('sessions').scrollHeight <= document.getElementById('sessions').clientHeight + 1")


def test_r676_an_opened_touch_row_keeps_the_whole_name(ui, app):  # noqa: F811
    _say(app, "a fairly long chat name")
    page = ui(320, 700, True)
    page.click("#sb-toggle")
    page.click("#sessions .chat .cm")
    page.wait_for_selector("#sessions .chat.open .cx", state="visible")
    name, row, act = (page.locator(s).first.bounding_box() for s in
                      ("#sessions .chat.open .ct", "#sessions .chat.open", "#sessions .chat.open .cx"))
    assert name["width"] > row["width"] * .8 and act["y"] >= name["y"] + name["height"] - 1


@pytest.mark.parametrize("tool,args,title,shown", [
    ("run_command", {"command": "make all"}, "Run this command?", "make all"),
    ("write_file", {"path": "x.txt", "content": "y"}, "Write this file?", "path: x.txt"),
])
def test_r677_the_approval_box_asks_in_plain_words(ui, app, tool, args, title, shown):  # noqa: F811
    app.s.approve_timeout = 30
    page = ui()
    app.state["prov"] = FakeProvider([TurnResult(text="", tool_calls=[ToolCall(id="1", name=tool, arguments=args)], stop_reason="tool_use"),
                                      TurnResult(text="ok", stop_reason="end")])
    assert call(app, "/api/send", {"text": "go"})[0] == 200
    page.wait_for_selector("#approve[open]")
    assert page.inner_text("#ap-title") == title and shown in page.inner_text("#ap-args")
    assert "command:" not in page.inner_text("#ap-args")
    assert page.inner_text("#ap-left").startswith("Denied automatically in ")
    page.click("#ap-deny")
    assert wait_for(lambda: "done" in types(app))


def test_r677_a_sleeping_model_is_not_shown_as_an_error(ui, app):  # noqa: F811
    app.e._live_name_cache[app.e._provider_key] = (None, __import__("time").time())
    page = ui()
    page.wait_for_function("document.getElementById('model').textContent.includes('asleep')")
    assert "bad" not in page.get_attribute("#model", "class").split()


def test_r677_plain_words_and_named_checkboxes(ui, app):  # noqa: F811
    _say(app, "list", reply="- [ ] verify the backup\n- [x] schedule")
    assert call(app, "/api/notes/create", {"title": "n", "text": "body", "type": "personal"})[0] == 200
    page = ui()
    page.wait_for_selector("#log li.task input")
    assert page.get_attribute("#log li.task input >> nth=0", "aria-label") == "verify the backup"
    page.click("#files-btn")
    assert page.locator("#fl-tabs .tab").all_inner_texts() == ["Attached", "Created"]
    page.click("#fl-tabs .tab[data-kind=outputs]")
    page.wait_for_function("document.getElementById('fl-list').innerText === 'Nothing created yet.'")
    page.click("#notes-btn")
    page.wait_for_selector("#note-list .n")
    assert " tok" not in page.inner_text("#note-list .n")


def test_r677_the_commands_status_foot_is_low_on_a_phone(ui, app):  # noqa: F811
    _say(app, "hello")
    page = ui(390, 844, True)
    page.click("#cmd-btn")
    page.wait_for_selector("#more-body .mstat")
    tops = page.evaluate("[...document.querySelectorAll('#more-body .mtags span')].map(e => Math.round(e.getBoundingClientRect().top))")
    assert len(set(tops)) == 1                                           # the tags are on one line
    assert page.eval_on_selector("#more-body .mstat", "e => getComputedStyle(e).paddingTop") == "4px"
    assert page.eval_on_selector("#more-body .mrow", "e => e.offsetHeight") >= 44


@pytest.mark.parametrize("width,touch", [(1280, False), (390, True)])
def test_r677_a_search_result_keeps_its_count_beside_the_name(ui, app, width, touch):  # noqa: F811
    _say(app, "a very long chat name that does not fit on one line of the sidebar", reply=LONG)
    page = ui(width, 800, touch)
    if touch:
        page.click("#sb-toggle")
    page.fill("#search", "zebra")
    page.wait_for_selector("#sessions .chat .chit")
    name, count, line = (page.locator("#sessions .chat " + s).first.bounding_box() for s in (".ct", ".cn", ".chit")) \
        if not touch else (page.locator("#sessions .chat " + s).first.bounding_box() for s in (".ct", ".cm", ".chit"))
    assert count["y"] < name["y"] + name["height"] and line["y"] >= name["y"] + name["height"] - 1


@pytest.mark.parametrize("width,touch", [(1280, False), (390, True), (320, True)])
def test_r676_renaming_a_chat_gets_the_whole_row(ui, app, width, touch):  # noqa: F811
    _say(app, "rename me")
    page = ui(width, 700, touch)
    if touch:
        page.click("#sb-toggle")
        page.click("#sessions .chat .cm")
    else:
        page.hover("#sessions .chat >> nth=0")
    page.click("#sessions .chat .cr")
    box, row = page.locator("#sessions form.nm input").bounding_box(), page.locator("#sessions .chat:has(form.nm)").bounding_box()
    assert box["width"] > row["width"] * .8
    assert page.locator("#sessions .chat:has(form.nm) .mini:visible").count() == 0
    assert box["y"] + box["height"] <= row["y"] + row["height"] + 1


def test_r676_the_note_type_is_readable_at_320(ui, app):  # noqa: F811
    assert call(app, "/api/notes/create", {"title": "n", "text": "body", "type": "personal"})[0] == 200
    page = ui(320, 700, True)
    page.click("#sb-toggle")
    page.click("#notes-btn")
    page.click("#note-list .n >> nth=0")
    page.wait_for_selector("#note-type", state="visible")
    room, need = page.evaluate("""(() => { const s = document.getElementById('note-type'), c = getComputedStyle(s),
        g = document.createElement('canvas').getContext('2d'); g.font = c.fontSize + ' ' + c.fontFamily;
        return [s.clientWidth - parseFloat(c.paddingLeft) - parseFloat(c.paddingRight), g.measureText('Personal').width]; })()""")
    assert room >= need, (room, need)
