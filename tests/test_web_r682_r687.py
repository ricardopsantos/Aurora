"""R682-R687: fixes from the review of all the web code."""
import gzip
import io
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from aurora import folders
from aurora.web import attach, export, server as web_server
from tests.test_web import TOKEN, app, call, types, wait_for  # noqa: F401
from tests.test_web_mobile import browser  # noqa: F401
from tests.test_web_r675_r677 import _say, ui  # noqa: F401

WEB = Path(web_server.__file__).parent


def _get(app, path, headers=None):  # noqa: F811
    req = urllib.request.Request(app.base + path, headers={"Authorization": f"Bearer {TOKEN}", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as ex:
        return ex.code, ex.headers, ex.read()


# ── R687: the server ───────────────────────────────────────────────────
def test_r687_replies_are_gzipped_only_when_asked(app):  # noqa: F811
    plain = _get(app, "/app.js")
    packed = _get(app, "/app.js", {"Accept-Encoding": "gzip, br"})
    assert plain[1]["Content-Encoding"] is None and packed[1]["Content-Encoding"] == "gzip"
    assert gzip.decompress(packed[2]) == plain[2] and len(packed[2]) < len(plain[2]) / 2
    assert _get(app, "/app.js", {"Accept-Encoding": "gzip;q=0"})[1]["Content-Encoding"] is None


def test_r687_an_unchanged_page_is_not_sent_again(app):  # noqa: F811
    for path in ("/", "/manifest.webmanifest"):
        code, headers, body = _get(app, path)
        assert code == 200 and headers["ETag"] and body
        code, _, body = _get(app, path, {"If-None-Match": headers["ETag"]})
        assert code == 304 and body == b""


def test_r687_null_is_not_the_word_none(app):  # noqa: F811
    assert call(app, "/api/send", {"text": None})[0] == 400
    code, d = call(app, "/api/notes/create", {"title": None, "text": None})
    assert code == 200
    n = call(app, "/api/notes/" + d["id"])[1]
    assert n["title"] == "" and n["text"] == ""
    assert call(app, "/api/notes/save", {"id": d["id"], "title": "t", "text": None})[0] == 400


def test_r687_an_upload_cut_short_is_refused(app):  # noqa: F811
    import socket
    host, port = app.base.split("//")[1].split(":")
    with socket.create_connection((host, int(port)), timeout=5) as s:
        s.sendall((f"POST /api/attach HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {TOKEN}\r\n"
                   "X-Filename: a.txt\r\nContent-Length: 100\r\n\r\nhalf").encode())
        s.shutdown(socket.SHUT_WR)
        assert b" 400 " in s.recv(4096).split(b"\r\n")[0]
    assert not [f for f in attach.files("input") if f["name"].endswith("a.txt")]


def test_r687_folder_names_are_one_line(app):  # noqa: F811
    fid = call(app, "/api/folder/create", {"name": "two\nlines   here"})[1]["id"]
    assert [f["name"] for f in folders.view()["folders"] if f["id"] == fid] == ["two lines here"]
    call(app, "/api/folder/rename", {"id": fid, "name": "a\tb"})
    assert [f["name"] for f in folders.view()["folders"] if f["id"] == fid] == ["a b"]


def test_r687_previews(app, tmp_path):  # noqa: F811
    wide = tmp_path / "wide.txt"
    wide.write_bytes("héllo".encode("utf-16"))
    assert attach.preview_text(wide)["text"] == "héllo"
    assert attach.preview_kind("a.aac") == "audio"
    real = attach.process
    try:
        attach.process = lambda name, data: {"text": "short", "cut": True}
        doc = tmp_path / "a.docx"
        doc.write_bytes(b"x")
        assert attach.preview_text(doc)["cut"] is True
    finally:
        attach.process = real


def test_r687_export_markdown():
    assert export.markdown("3. c\n4. d").startswith('<ol start="3">')
    assert export.markdown("1. a").startswith("<ol><li>")
    assert 'href="https://en.wikipedia.org/wiki/A_(b)"' in export.markdown("[a](https://en.wikipedia.org/wiki/A_(b))")
    table = export.markdown("| a | b |\n|---|---|\n| x \\| y | z |")
    assert "<td>x | y</td><td>z</td>" in table


def test_r687_vision_keeps_its_last_answer(app):  # noqa: F811
    e = app.s.engine
    key = (e.current.get("provider"), e.current.get("model"))
    app.s._vision_cache[key] = (time.monotonic() - 10_000, True)
    assert app.s.vision() is True


# ── R682: the chat list ────────────────────────────────────────────────
def test_r682_a_chat_row_shows_its_age(ui, app):  # noqa: F811
    _say(app, "an old chat")
    page = ui()
    page.wait_for_selector("#sessions .chat .ca")
    assert page.evaluate("typeof agoShort") == "function"
    assert page.evaluate("agoShort(Date.now() - 3 * 86400000)") != page.evaluate("agoShort(Date.now())")
    assert page.inner_text("#sessions .chat .ca") != "just now"


def test_r682_a_list_that_cannot_load_says_so(ui, app):  # noqa: F811
    page = ui()
    page.wait_for_timeout(800)
    page.route("**/api/sessions?*", lambda r: r.abort())
    page.evaluate("document.getElementById('sessions').replaceChildren(); void chatList()")
    page.wait_for_selector("#sessions .empty")
    assert "Could not load" in page.inner_text("#sessions")
    page.unroute("**/api/sessions?*")
    page.click("#sessions button:has-text('Try again')")
    page.wait_for_function("!document.querySelector('#sessions').textContent.includes('Could not load')")


def test_r682_a_failed_delete_leaves_the_chat_open(ui, app):  # noqa: F811
    _say(app, "keep me")
    sid = call(app, "/api/state")[1]["session_id"]
    page = ui()
    page.route("**/api/chat/delete", lambda r: r.fulfill(status=500, body='{"error":"no"}'))
    page.evaluate("id => void deleteOpen(id, '/api/chat/delete', { id })", sid)
    for _ in range(80):             # page.wait_for_timeout lets the route answer
        page.wait_for_timeout(100)
        if types(app).count("reset") >= 2:
            break
    assert types(app).count("reset") >= 2                       # left, then opened again
    assert call(app, "/api/state")[1]["session_id"] == sid


# ── R683: writing and reading a reply ──────────────────────────────────
def test_r683_send_waits_for_a_file_being_attached(ui, app):  # noqa: F811
    page = ui()
    held = []
    page.route("**/api/attach", lambda r: held.append(r))
    page.set_input_files("input[type=file]", files=[{"name": "a.txt", "mimeType": "text/plain", "buffer": b"words"}])
    page.fill("#text", "with the file")
    page.click("#go")
    page.wait_for_timeout(500)
    assert "user" not in types(app)
    held[0].continue_()
    assert wait_for(lambda: "user" in types(app), 8)
    sent = [e for e in app.s.events if e["type"] == "user"][0]
    assert "a.txt" in json.dumps(sent)


def test_r683_offline_reads_say_so(ui):  # noqa: F811
    page = ui()
    errors = []
    page.route("**/api/usage", lambda r: r.abort())
    assert page.evaluate("getJSON('/api/usage')") is None
    page.wait_for_selector("text=offline: could not load this")
    assert not errors


def test_r683_enter_saves_the_token(ui):  # noqa: F811
    page = ui()
    page.evaluate("window.saved = 0; document.getElementById('token-save').onclick = () => window.saved++; 0")   # a bare function would be called
    page.evaluate("document.getElementById('token').dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }))")
    assert page.evaluate("window.saved") == 1


# ── R684: notes ────────────────────────────────────────────────────────
def test_r684_autosave_does_not_fetch_the_whole_list(ui, app):  # noqa: F811
    call(app, "/api/notes/create", {"title": "first", "text": "x"})
    page = ui()
    page.click("#notes-btn")
    page.wait_for_function("document.querySelector('#note-title').value === 'first'")
    if page.is_visible("#note-view"):
        page.click("#note-mode")
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/notes?" in r.url else None)
    page.fill("#note-title", "renamed")
    page.wait_for_function("document.querySelector('#note-list .n b').textContent === 'renamed'")
    assert asked == []


def test_r684_copy_in_view_mode_copies(ui, app):  # noqa: F811
    call(app, "/api/notes/create", {"title": "t", "text": "the body"})
    page = ui()
    page.click("#notes-btn")
    page.wait_for_selector("#note-view:visible")
    page.evaluate("""navigator.clipboard.writeText = () => Promise.reject(new Error('no'));
        document.addEventListener('copy', () => { const a = document.activeElement; window.copied = (a.value || '').slice(a.selectionStart, a.selectionEnd); })""")
    page.click("#note-copy")
    page.wait_for_function("window.copied === 'the body'")


# ── R685: files and offline ────────────────────────────────────────────
def test_r685_a_tab_that_cannot_load_never_shows_the_other_tab(ui, app):  # noqa: F811
    attach.save_original("mine.txt", b"x")
    page = ui()
    page.click("#files-btn")
    page.wait_for_selector("#fl-list .fl-row")
    page.route("**/api/files?kind=outputs", lambda r: r.abort())
    page.click("#fl-tabs .tab[data-kind=outputs]")
    page.wait_for_selector("#fl-list button:has-text('Try again')")
    assert page.query_selector("#fl-list .fl-row") is None


def test_r685_the_offline_shell_holds_the_script():
    sw = (WEB / "sw.js").read_text()
    assert "'/app.js'" in sw.split("const SHELL")[1].split("\n")[0]
    assert "res.status === 502" in sw


# ── R686: look and keyboard ────────────────────────────────────────────
def test_r686_dark_theme_contrast_and_browser_bar(ui):  # noqa: F811
    page = ui()
    page.evaluate("setTheme('dark')")
    assert set(page.eval_on_selector_all("meta[name=theme-color]", "m => m.map(e => e.content)")) == {"#1a1a1a"}
    colour = page.evaluate("""(() => { const b = document.createElement('button'); b.className = 'btn danger'; document.body.append(b);
        const c = getComputedStyle(b).color; b.remove(); return c; })()""")
    assert colour == "rgb(26, 26, 26)"
    page.evaluate("setTheme('light')")
    assert set(page.eval_on_selector_all("meta[name=theme-color]", "m => m.map(e => e.content)")) == {"#ffffff"}


def test_r686_dialogs_have_names(ui):  # noqa: F811
    page = ui()
    assert page.eval_on_selector_all("dialog", "d => d.filter(e => !e.getAttribute('aria-labelledby')).map(e => e.id)") == []


def test_r686_copied_shows_on_a_phone(ui, app):  # noqa: F811
    _say(app, "q", reply="the answer")
    page = ui(390, 844, True)
    page.click(".acts .btn.act >> nth=0")
    page.wait_for_selector(".btn.act.said span:visible")


def test_r682_a_folder_opens_before_the_server_answers(ui, app):  # noqa: F811
    fid = call(app, "/api/folder/create", {"name": "work"})[1]["id"]
    call(app, "/api/folder/open", {"id": fid, "open": False})
    page = ui()
    head = f"#sessions [data-folder='{fid}'] .fh"
    page.wait_for_selector(head)
    page.wait_for_timeout(800)
    held = []
    page.route("**/api/folder/open", lambda r: held.append(r))
    page.click(head)
    page.wait_for_function(f"document.querySelector(\"[data-folder='{fid}']\").classList.contains('open')", timeout=1500)
    assert page.get_attribute(head, "aria-expanded") == "true"
    held[0].continue_()


def test_r683_an_approval_is_answered_once(ui):
    page = ui()
    page.wait_for_timeout(800)
    held = []
    page.route("**/api/approve", lambda r: held.append(r))
    page.evaluate("showApproval({ id: 'x', tool: 'run_command', args: 'ls', t: Date.now() / 1000, timeout: 60, id_: 0 })")
    page.click("#ap-deny")
    page.wait_for_function("document.getElementById('ap-deny').disabled")
    page.wait_for_timeout(200)
    assert len(held) == 1
    held[0].fulfill(status=500, body='{"error":"no"}')
    page.wait_for_function("!document.getElementById('ap-deny').disabled")      # it did not arrive: ask again


def test_r683_editing_a_waiting_message_keeps_the_caret(ui):
    page = ui()
    page.wait_for_timeout(800)
    page.evaluate("queued = ['hello world', 'second']; paintQueue()")
    page.click("#queue button[title*='Edit'] >> nth=0")
    page.evaluate("document.querySelector('#queue textarea').setSelectionRange(2, 2); queued.push('third'); paintQueue()")
    assert page.evaluate("document.querySelector('#queue textarea').selectionStart") == 2
    page.evaluate("document.querySelector('#queue textarea').value = 'changed'; document.querySelector('#queue textarea').dispatchEvent(new Event('input')); queued.shift(); paintQueue()")
    assert page.query_selector("#queue textarea") is None
    assert "your edit was not applied" in page.inner_text("#log")


def test_r683_a_refused_waiting_message_returns_to_the_box(ui):
    page = ui()
    page.wait_for_timeout(800)
    page.route("**/api/send", lambda r: r.fulfill(status=400, body='{"error":"not accepted"}'))
    page.evaluate("outbox.push({ id: 'abc', text: 'do not lose me' }); saveOutbox(); void flushOutbox()")
    page.wait_for_function("document.getElementById('text').value === 'do not lose me'")


def test_r683_a_replayed_chat_has_one_set_of_reply_buttons(ui, app):  # noqa: F811
    _say(app, "one", reply="first")
    _say(app, "two", reply="second")
    page = ui()
    page.wait_for_selector(".acts")
    page.wait_for_timeout(500)
    assert page.eval_on_selector_all("#log .acts", "a => a.length") == 1
    assert "second" in page.inner_text("#log")


def test_r684_typing_a_hash_names_the_highlighted_note(ui, app):  # noqa: F811
    call(app, "/api/notes/create", {"title": "alpha", "text": "x"})
    page = ui()
    page.wait_for_timeout(800)
    page.fill("#text", "#al")
    page.wait_for_selector("#npick:visible button")
    assert page.get_attribute("#text", "aria-activedescendant") == "npick-0"
    page.keyboard.press("Escape")
    assert page.get_attribute("#text", "aria-activedescendant") is None


def test_r685_a_format_the_browser_cannot_show_is_not_fetched(ui, app):  # noqa: F811
    attach.save_original("song.wma", b"x")
    page = ui()
    asked = []
    page.on("request", lambda r: asked.append(r.url) if "/api/files/file" in r.url else None)
    page.click("#files-btn")
    page.click("#fl-list .fl-open")
    page.wait_for_selector("#pv-body .empty")
    assert "No preview" in page.inner_text("#pv-body") and not asked
