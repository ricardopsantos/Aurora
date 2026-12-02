"""R630-R631: a summary on every note, and the Markdown editor."""
import json

import pytest

from aurora.web import notes
from tests.test_web import app, call, wait_for  # noqa: F401  (fixture)
from tests.test_web_mobile import browser  # noqa: F401  (fixture)


@pytest.mark.parametrize("kind", notes.TYPES)
def test_summary_is_kept_cut_and_searched(app, kind):
    nid = call(app, "/api/notes/create", {"title": "T", "text": "body", "type": kind, "summary": " a  zebra\nline "})[1]["id"]
    assert call(app, "/api/notes/" + nid)[1]["summary"] == "a zebra line"
    row = call(app, "/api/notes?q=ZEBRA")[1]["notes"][0]
    assert row["id"] == nid and row["summary"] == "a zebra line"
    assert call(app, "/api/notes/save", {"id": nid, "title": "T", "text": "body2", "summary": "x" * 300})[0] == 200
    assert len(call(app, "/api/notes/" + nid)[1]["summary"]) == 160
    for body in ({}, {"summary": 5}, {"summary": None}):            # an older page, or a wrong type: the summary stays
        assert call(app, "/api/notes/save", {"id": nid, "title": "T", "text": "b", **body})[0] == 200
        assert len(call(app, "/api/notes/" + nid)[1]["summary"]) == 160
    call(app, "/api/notes/save", {"id": nid, "title": "T", "text": "b", "summary": ""})
    assert call(app, "/api/notes/" + nid)[1]["summary"] == ""


def test_old_and_damaged_index_entries(app):
    nid = call(app, "/api/notes/create", {"title": "T", "text": "b"})[1]["id"]
    f = app.tmp / "home" / "web-notes" / "index.json"
    for bad in (7, None, "gone"):
        d = json.loads(f.read_text())
        d[nid].pop("summary", None)
        if bad != "gone":
            d[nid]["summary"] = bad
        f.write_text(json.dumps(d))
        assert call(app, "/api/notes?q=t")[1]["notes"][0]["summary"] == "" and call(app, "/api/notes/" + nid)[1]["summary"] == ""


@pytest.mark.parametrize("w,h,mobile", [(1280, 800, False), (360, 640, True)])
def test_editor(browser, app, w, h, mobile):
    nid = call(app, "/api/notes/create", {"title": "Alpha", "text": "", "type": "skills"})[1]["id"]
    ctx = browser.new_context(viewport={"width": w, "height": h}, is_mobile=mobile, has_touch=mobile)
    page = ctx.new_page()
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("localStorage.setItem('aurora_web_token', 't0k')")
    page.goto(app.base + "/?notes=" + nid)
    page.wait_for_function("document.getElementById('note-title').value === 'Alpha'")
    page.fill("#note-summary", "s" * 200)
    assert len(page.input_value("#note-summary")) <= 160 or wait_for(lambda: len(notes.get(nid)["summary"]) == 160)
    page.fill("#note-summary", "What it does")
    assert page.inner_text("#note-sum-n") == "12/160"
    page.wait_for_selector("#note-list .n:has-text('What it does')", state="attached")
    val = lambda: page.input_value("#note-text")

    def edit(value, a, b, what):
        page.fill("#note-text", value)
        page.evaluate("([a, b]) => { const t = document.getElementById('note-text'); t.focus(); t.setSelectionRange(a, b); }", [a, b])
        for x in what:
            if x.startswith("+"):
                page.keyboard.press(x[1:])
            else:
                page.click(f"#note-tools [data-md={x}]")
        return val()
    assert edit("hello world", 0, 5, ["bold"]) == "**hello** world"
    assert edit("hello world", 0, 5, ["bold", "italic"]) == "***hello*** world"
    assert edit("hello world", 0, 5, ["bold", "bold"]) == "hello world"
    assert edit("hello world", 0, 5, ["+Control+b", "+Control+b"]) == "hello world"
    assert edit("hello world", 0, 5, ["italic", "italic"]) == "hello world"
    assert edit("a\nb", 0, 3, ["ul"]) == "- a\n- b"
    assert edit("a\nb", 0, 3, ["ul", "ol"]) == "1. a\n2. b"
    assert edit("a\nb", 0, 3, ["ol", "task"]) == "- [ ] a\n- [ ] b"
    assert edit("a\nb", 0, 3, ["task", "task"]) == "a\nb"
    assert edit("a\nb", 0, 3, ["quote"]) == "> a\n> b"
    assert edit("a\nb", 0, 3, ["quote", "quote"]) == "a\nb"
    assert edit("x", 1, 1, ["head"]) == "# x"
    assert edit("x", 1, 1, ["head"] * 4) == "x"
    assert edit("x", 0, 1, ["code"]) == "`x`"
    assert edit("x", 0, 1, ["strike"]) == "~~x~~"
    assert edit("x", 0, 1, ["fence"]) == "```\nx\n```\n"
    assert edit("x", 0, 1, ["link"]) == "[x](https://)"
    assert edit("x", 0, 1, ["bold", "undo"]) == "x"
    assert edit("x", 0, 1, ["bold", "undo", "redo"]) == "**x**"
    assert edit("a\nb", 0, 3, ["+Tab"]) == "  a\n  b"
    assert edit("  a\n  b", 0, 7, ["+Shift+Tab"]) == "a\nb"
    assert edit("> q", 3, 3, ["+Enter"]) == "> q\n> "
    assert edit("> q\n> ", 6, 6, ["+Enter"]) == "> q\n"
    assert edit("- q", 3, 3, ["+Enter", "+Control+z"]) == "- q"
    assert edit("x y", 0, 1, ["+`"]) == "`x` y"
    assert edit("x y", 0, 1, ["+*"]) == "*x* y"
    page.fill("#note-text", "see docs")
    page.evaluate("""() => { const t = document.getElementById('note-text'); t.focus(); t.setSelectionRange(4, 8);
        const d = new DataTransfer(); d.setData('text/plain', 'https://example.com/a'); t.dispatchEvent(new ClipboardEvent('paste', {clipboardData: d, cancelable: true, bubbles: true})); }""")
    assert val() == "see [docs](https://example.com/a)"
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.fill("#note-text", "## Big\n\n- [ ] one\n- two\n\n" + "para\n\n" * 5)
    if mobile:
        assert not page.is_visible("#note-split")
        assert page.evaluate("[...document.querySelectorAll('#note-tools .ib')].every(b => b.offsetWidth >= 44 && b.offsetHeight >= 44)")
    else:
        page.click("#note-split")
        page.wait_for_selector("#note-view h2, #note-view h3, #note-view h4")
        assert page.is_visible("#note-text") and page.is_visible("#note-view")
        page.locator("#note-text").press_sequentially("LIVE")
        page.wait_for_selector("#note-view:has-text('LIVE')")
    page.click("#note-mode")
    assert not page.is_visible("#note-tools") and not page.is_visible("#note-text")
    assert wait_for(lambda: "## Big" in notes.get(nid)["text"] and notes.get(nid)["summary"] == "What it does")
    page.goto(app.base + "/?notes=" + nid)
    page.wait_for_function("document.getElementById('note-summary').value === 'What it does' && document.getElementById('note-summary').offsetHeight > 20")
    page.evaluate("closePanel()")
    page.click("#skills-btn")
    page.wait_for_selector("#skills-list .sum:has-text('What it does')")
    assert not errors, errors
    ctx.close()
