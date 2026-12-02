"""R688-R696: fixes from the third review of all the web code."""
import io
import threading
import zipfile
from pathlib import Path

from aurora import session as sessions
from aurora.web import attach, export, server as web_server
from tests.test_web import TOKEN, app, call, types, wait_for  # noqa: F401
from tests.test_web_mobile import browser  # noqa: F401
from tests.test_web_r675_r677 import _say, ui  # noqa: F401

WEB = Path(web_server.__file__).parent


# ── R688: the end of a turn ────────────────────────────────────────────
def test_r688_done_is_out_before_another_turn_can_start(app):  # noqa: F811
    s = app.s
    real, free = s.emit, []

    def emit(kind, **kw):
        if kind == "done":
            def other():                      # what a send() on another thread has to take first
                got = s.cond.acquire(timeout=0.2)
                free.append(got)
                if got:
                    s.cond.release()
            t = threading.Thread(target=other)
            t.start()
            t.join()
        return real(kind, **kw)

    s.emit = emit
    _say(app, "hello")
    assert free == [False]


def test_r688_a_retried_message_still_names_the_outputs_folder(app):  # noqa: F811
    _say(app, "make it")
    app.e.system = "bare"                     # what a reset or a resume leaves
    before = types(app).count("done")
    assert call(app, "/api/retry", {})[0] == 200
    assert wait_for(lambda: types(app).count("done") > before)
    assert str(attach.outputs_dir()) in app.e.system


# ── R689: a resumed chat ───────────────────────────────────────────────
def test_r689_history_shows_names_not_the_attached_text(app):  # noqa: F811
    app.e.messages[:] = [
        {"role": "user", "content": "[File: a.txt]\nSECRET BODY\n[End of file]\n\nread it", "images": ["x"]},
        {"role": "assistant", "content": None},
        {"role": "assistant", "content": [{"type": "text", "text": "done reading"}]},
    ]
    assert app.s._history() == [
        {"role": "user", "text": "📎 a.txt\nread it", "images": 1},
        {"role": "assistant", "text": "done reading"}]


def test_r689_a_resumed_chat_can_be_copied_and_edited(ui, app):  # noqa: F811
    _say(app, "first question", reply="first answer")
    sid = call(app, "/api/state")[1]["session_id"]
    call(app, "/api/command", {"name": "clear"})
    page = ui()
    page.wait_for_timeout(800)
    assert call(app, "/api/resume", {"id": sid})[0] == 200
    page.wait_for_selector(".acts button[title^='Copy this reply']")
    page.click(".acts button[title^='Change your last message']")
    assert page.input_value("#text") == "first question"


# ── R690: retried prompts ──────────────────────────────────────────────
def test_r690_a_replaced_prompt_is_not_copied_viewed_or_counted(app):  # noqa: F811
    _say(app, "wrong words", reply="wrong answer")
    before = types(app).count("done")
    assert call(app, "/api/retry", {"text": "right words"})[0] == 200
    assert wait_for(lambda: types(app).count("done") > before)
    sid = app.e.session.id
    for text in (app.s.chat_text(), sessions.export_markdown(sid)):
        assert "right words" in text and "wrong" not in text
    sessions._PROMPTS.clear()
    assert sessions.count_prompts(sid) == 1


# ── R691: leaving a chat or an edit ────────────────────────────────────
def test_r691_cancel_edit_brings_the_draft_back(ui, app):  # noqa: F811
    _say(app, "asked before")
    page = ui()
    page.wait_for_selector(".acts button[title^='Change your last message']")
    page.fill("#text", "half written")
    page.click(".acts button[title^='Change your last message']")
    page.fill("#text", "asked better")
    assert page.evaluate("localStorage.getItem(DRAFT_KEY)") == "half written"
    page.click("#edit-cancel")
    assert page.input_value("#text") == "half written"


def test_r691_a_new_chat_ends_the_edit(ui, app):  # noqa: F811
    _say(app, "asked before")
    page = ui()
    page.wait_for_selector(".acts button[title^='Change your last message']")
    page.click(".acts button[title^='Change your last message']")
    assert call(app, "/api/command", {"name": "clear"})[0] == 200
    page.wait_for_selector("#editing", state="hidden")
    assert page.input_value("#text") == "" and page.evaluate("editMode") is False


def test_r691_a_restarted_server_leaves_the_page_idle(ui):  # noqa: F811
    page = ui()
    page.evaluate("setBusy(true); cur = { el: add('msg reply', ''), raw: 'x' }; forgetChat(); setBusy(false); 0")
    assert page.evaluate("cur") is None and page.is_hidden("#stop")
    js = (WEB / "app.js").read_text()
    restart = js.split("ev.type === 'restart'")[1].split("lastId = ev.id")[0]
    for call_ in ("forgetChat()", "endEdit()", "closeApproval(", "setBusy(false)"):
        assert call_ in restart


# ── R692: opened while the server is away ──────────────────────────────
def test_r692_the_opening_steps_run_once_the_server_answers(browser, app):  # noqa: F811
    from tests.test_web_r675_r677 import TOKEN_JS
    ctx = browser.new_context(service_workers="block")
    page = ctx.new_page()
    try:
        page.add_init_script(TOKEN_JS)
        page.route("**/api/state", lambda r: r.abort())
        page.route("**/api/stream*", lambda r: r.abort())
        page.goto(app.base)
        page.wait_for_timeout(800)
        assert page.evaluate("started") is False
        page.unroute("**/api/state")
        page.unroute("**/api/stream*")
        for _ in range(100):
            page.wait_for_timeout(100)
            if page.evaluate("started"):
                break
        assert page.evaluate("started") is True and page.evaluate("bootId.length > 0")
    finally:
        ctx.close()


# ── R693: smaller page fixes ───────────────────────────────────────────
def test_r693_the_commit_point_stays_outside_fences(ui):  # noqa: F811
    page = ui()
    at = "([s, f]) => commitPoint(s, f)"
    assert page.evaluate(at, ["a\n\nb", 0]) == 3
    assert page.evaluate(at, ["```\na\n\nb\n```\n\nc", 0]) == 14
    assert page.evaluate(at, ["```\na\n\nb", 0]) == 0
    assert page.evaluate(at, ["- a\n\n- b", 0]) == 0
    assert page.evaluate(at, ["a\n\nb\n\nc", 3]) == 6
    assert page.evaluate(at, ["~~~~\n~~~\n\nx", 0]) == 0


def test_r693_a_closed_usage_window_stays_closed(ui):  # noqa: F811
    page = ui()
    page.evaluate("openUsage()")
    page.evaluate("document.getElementById('view').close(); repaintUsage(); 0")
    page.wait_for_timeout(500)
    assert page.evaluate("document.getElementById('view').open") is False


def test_r693_a_file_too_large_is_not_uploaded(ui):  # noqa: F811
    page = ui()
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/attach" in r.url else None)
    page.evaluate("readFiles([new File([new Uint8Array(20000001)], 'big.txt')])")
    page.wait_for_selector("text=big.txt: send 1 byte to 20 MB")
    assert asked == []


# ── R694: documents ────────────────────────────────────────────────────
def test_r694_bare_links_and_titles():
    html = export.markdown("see https://en.wikipedia.org/wiki/A_(b). (or https://example.org/x)")
    assert 'href="https://en.wikipedia.org/wiki/A_(b)"' in html
    assert 'href="https://example.org/x"' in html and "</a>)" in html
    assert export._plain_title("# fix _this_ in my_file.py") == "fix this in my_file.py"


def test_r694_tab_stops_are_not_tabs():
    xml = ('<w:document xmlns:w="w"><w:body><w:p><w:pPr><w:tabs><w:tab w:val="left" w:pos="720"/></w:tabs></w:pPr>'
           '<w:r><w:t>a</w:t><w:tab/><w:t>b</w:t></w:r></w:p></w:body></w:document>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("word/document.xml", xml)
    assert attach._docx(buf.getvalue()) == "a\tb"


def test_r694_a_pdf_with_only_an_owner_password_opens(monkeypatch):
    import pypdf
    w = pypdf.PdfWriter()
    w.add_blank_page(72, 72)
    for user, ok in (("", True), ("secret", False)):
        buf = io.BytesIO()
        other = pypdf.PdfWriter()
        other.add_blank_page(72, 72)
        other.encrypt(user_password=user, owner_password="owner", algorithm="RC4-128")
        other.write(buf)
        if ok:
            assert "--- page 1 ---" in attach._pdf(buf.getvalue())
        else:
            try:
                attach._pdf(buf.getvalue())
                raise AssertionError("opened")
            except attach.Unsupported:
                pass


def test_r694_a_preview_drops_the_bom(tmp_path):
    f = tmp_path / "a.md"
    f.write_bytes(b"\xef\xbb\xbf# Title")
    assert attach.preview_text(f)["text"] == "# Title"


def test_r694_an_expect_that_is_not_an_object_is_refused(app):  # noqa: F811
    code, d = app.s.model_edit("delete", {"i": 0, "expect": "x"})
    assert code == 409


# ── R695, R696 ─────────────────────────────────────────────────────────
def test_r695_notes_searches_are_bounded():
    sw = (WEB / "sw.js").read_text()
    assert "MAX_SEARCHES = 10" in sw and "trim(c, isSearch, MAX_SEARCHES)" in sw


def test_r696_phone_title_and_line_numbers(ui, app):  # noqa: F811
    page = ui(width=390, height=844, touch=True)
    size = "id => parseFloat(getComputedStyle(document.getElementById(id)).fontSize)"
    assert page.evaluate(size, "note-title") > 20
    assert page.evaluate(size, "cfg-gutter") == page.evaluate(size, "cfg-text") == 16


def test_r696_folding_commands_hides_every_button(ui):  # noqa: F811
    page = ui(url="/v1")
    page.evaluate("fold(document.querySelector('[data-fold=commands]'), false); 0")
    assert page.is_hidden("#undo-btn") and page.is_hidden("[data-cmd=clear]")
