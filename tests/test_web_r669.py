"""R669: small faults of the web page: dragged text, an edit with new attachments, replayed events after a restart,
a refused token, answers that arrive late, double taps, and typing while the config is saved."""
from tests.test_web import app, call  # noqa: F401
from tests.test_web_mobile import browser  # noqa: F401
from tests.test_web_r645_r652 import _page

DESK = (1280, 800)


def _open(browser, app):  # noqa: F811
    ctx, page, _ = _page(browser, app, {}, DESK)
    page.wait_for_timeout(400)
    return ctx, page


def _wait(page, held, n=1):
    for _ in range(150):
        if len(held) >= n:
            return
        page.wait_for_timeout(20)
    raise AssertionError(f"{len(held)} requests, expected {n}")


def test_r669_dragged_text_is_left_to_the_browser(browser, app):  # noqa: F811
    ctx, page = _open(browser, app)
    left = page.evaluate("""() => { const d = new DataTransfer(); d.setData('text/plain', 'x');
        return document.getElementById('text').dispatchEvent(new DragEvent('drop', { dataTransfer: d, bubbles: true, cancelable: true })); }""")
    assert left, "the drop of plain text was cancelled"
    ctx.close()


def test_r669_an_edit_with_new_attachments_is_not_sent_without_them(browser, app):  # noqa: F811
    ctx, page = _open(browser, app)
    sent = []
    page.route("**/api/retry", lambda r: (sent.append(1), r.fulfill(json={"ok": True})))
    page.evaluate("editMode = true; fileChips.push({ name: 'a.txt', text: 'x' }); paintChips(); document.getElementById('text').value = 'again'")
    page.evaluate("submitMessage()")
    assert not sent and page.input_value("#text") == "again"
    assert "attachments" in page.inner_text("#log")
    ctx.close()


def test_r669_events_after_a_restart_are_live(browser, app):  # noqa: F811
    ctx, page = _open(browser, app)
    marker = 'data: {"id": 0, "type": "restart", "boot": "another-run", "last": 777}\n\n'
    page.route("**/api/stream**", lambda r: r.fulfill(body=marker, content_type="text/event-stream"))
    page.reload()
    page.wait_for_function("replayUntil === 777", timeout=15000)
    ctx.close()


def test_r669_the_restart_marker_says_where_the_new_log_ends(app):  # noqa: F811
    app.s.emit("notify", text="one")
    got = app.s.wait_events(app.s.events[-1]["id"], 0, "another-run")
    assert got[0]["type"] == "restart" and got[0]["last"] == app.s.events[-1]["id"]


def test_r669_a_waiting_message_survives_a_refused_token(browser, app):  # noqa: F811
    ctx, page = _open(browser, app)
    page.route("**/api/send", lambda r: r.fulfill(status=401, json={"error": "missing or bad bearer token"}))
    page.evaluate("() => { outbox.push({ id: 'w1', text: 'keep me', images: [], image_paths: [], files: [] }); saveOutbox(); flushOutbox(); }")
    page.wait_for_timeout(300)
    assert page.evaluate("outbox.map(x => x.text)") == ["keep me"]
    assert "bearer token" in page.inner_text("#log")
    ctx.close()


def test_r669_the_chat_opened_last_fills_the_viewer(browser, app):  # noqa: F811
    ctx, page = _open(browser, app)
    page.evaluate("""async () => { const real = window.fetch; let release;
        window.fetch = (u, o) => String(u).endsWith('/api/sessions/aaa') ? new Promise(r => { release = r; })
            : String(u).endsWith('/api/sessions/bbb') ? Promise.resolve(new Response('{"markdown": "second chat"}')) : real(u, o);
        const first = openSession('aaa'); await openSession('bbb');
        release(new Response('{"markdown": "first chat"}')); await first; }""")
    assert page.inner_text("#view-body").strip() == "second chat"
    ctx.close()


def test_r669_two_quick_taps_open_one_model_menu(browser, app):  # noqa: F811
    ctx, page = _open(browser, app)
    held = []
    page.route("**/api/models", lambda r: held.append(r))
    page.evaluate("document.getElementById('model').click(); document.getElementById('model').click()")
    page.wait_for_timeout(300)
    for r in held:
        r.continue_()
    page.wait_for_selector("#model-menu")
    page.wait_for_timeout(300)
    assert page.locator("#model-menu").count() == 1
    ctx.close()


def test_r669_two_quick_taps_ask_for_the_microphone_once(browser, app):  # noqa: F811
    ctx, page = _open(browser, app)
    page.evaluate("""() => { window.asked = 0; const m = { getUserMedia: () => { window.asked++; return new Promise(() => {}); } };
        Object.defineProperty(navigator, 'mediaDevices', { value: m, configurable: true });
        const b = document.getElementById('mic'); b.onclick(); b.onclick(); }""")
    assert page.evaluate("window.asked") == 1
    ctx.close()


def test_r669_a_late_preview_adds_nothing_to_the_next_file(browser, app):  # noqa: F811
    ctx, page = _open(browser, app)
    held = []

    def files(r):
        if "name=one.txt" in r.request.url and "text=1" in r.request.url:
            held.append(r)
        elif "text=1" in r.request.url:
            r.fulfill(json={"kind": "text", "text": "two", "cut": False})
        else:
            r.fulfill(json={"files": []})
    page.route("**/api/files**", files)
    page.evaluate("previewFile('outputs', 'one.txt'); 0")
    _wait(page, held)
    page.evaluate("previewFile('outputs', 'two.txt')")
    held[0].fulfill(json={"kind": "text", "text": "one", "cut": True})
    page.wait_for_timeout(300)
    assert "Only the first part" not in page.inner_text("#pv-body")
    ctx.close()


def test_r669_text_typed_while_the_config_is_saved_is_kept(browser, app):  # noqa: F811
    ctx, page = _open(browser, app)
    held = []
    page.route("**/api/config/files", lambda r: r.fulfill(json={"files": [{"name": "config.yaml", "path": "/x/config.yaml", "text": "a: 1\n", "base": "b"}]}))
    page.route("**/api/config/save", lambda r: held.append(r))
    page.evaluate("openModels()")
    page.wait_for_selector("#models[open]")
    page.fill("#cfg-text", "a: 2\n")
    page.click("#cfg-save")
    _wait(page, held)
    page.fill("#cfg-text", "a: 3\n")
    held[0].fulfill(json={"ok": True, "saved": True})
    page.wait_for_function("document.getElementById('cfg-msg').textContent.startsWith('Saved')")
    assert page.input_value("#cfg-text") == "a: 3\n"
    ctx.close()
