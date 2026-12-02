"""R460: a note opened by link (`/?note=<id>`) is loaded into a chat at once, sent with the next message (R634)."""
import pathlib

from tests.test_web import app, call, wait_for  # noqa: F401  (fixture)
from tests.test_web_r401 import _seen


def _say(app, seen, text):
    n = len(seen)
    assert call(app, "/api/send", {"text": text})[0] == 200
    assert wait_for(lambda: len(seen) > n and not app.s.busy)
    return seen[-1]


def test_r460_link_note_loads_into_a_new_or_the_current_chat(app):
    seen = _seen(app, 12)
    maria = call(app, "/api/notes/create", {"title": "Maria", "text": "MARIA TEXT"})[1]["id"]
    ana = call(app, "/api/notes/create", {"title": "Ana", "text": "ANA TEXT"})[1]["id"]
    assert call(app, "/api/state")[1]["chat_empty"] is True
    assert call(app, "/api/load-note", {"id": maria, "new_chat": False})[0] == 200
    assert any(ev["type"] == "notify" and "Maria" in ev.get("text", "") for ev in app.s.events)
    assert "MARIA TEXT" in _say(app, seen, "hi")
    # an edit to the note does not change the chat that has it; loading it again adds nothing (R634)
    call(app, "/api/notes/save", {"id": maria, "title": "Maria", "text": "EDITED"})
    assert call(app, "/api/load-note", {"id": maria, "new_chat": False})[0] == 200
    assert _say(app, seen, "again") == "again"
    assert call(app, "/api/load-note", {"id": ana, "new_chat": False})[0] == 200
    assert "ANA TEXT" in _say(app, seen, "more")
    sid = app.e.session.id
    assert call(app, "/api/load-note", {"id": maria, "new_chat": True})[0] == 200
    s = _say(app, seen, "fresh")
    assert "EDITED" in s and "ANA TEXT" not in s
    call(app, "/api/new", {})
    assert _say(app, seen, "plain") == "plain"
    assert call(app, "/api/resume", {"id": sid})[0] == 200
    assert _say(app, seen, "back") == "back" and "ANA TEXT" in str(app.e.messages) and "MARIA TEXT" in str(app.e.messages)
    assert call(app, "/api/load-note", {"id": "0" * 12, "new_chat": False})[0] == 404
    assert call(app, "/api/load-note", {"id": "../x", "new_chat": False})[0] == 404


def test_r506_the_system_prompt_reaches_the_model(app):
    _seen(app)
    prov, systems = app.state["prov"], []
    inner = prov.turn

    def turn(model, messages, system, *a, **k):
        systems.append(system)
        return inner(model, messages, system, *a, **k)
    prov.turn = turn
    app.e.system = (app.e.system or "") + "\nMARKER-506"
    assert call(app, "/api/send", {"text": "hi"})[0] == 200
    assert wait_for(lambda: systems)
    assert "MARKER-506" in systems[0]


def test_r460_page_has_the_link_handling():
    web = pathlib.Path(__file__).resolve().parent.parent / "aurora/web"
    js = (web / "app.js").read_text()
    assert 'id="note-link"' in (web / "index_v2.html").read_text()
    assert "/api/load-note" in js and "'/?note=' + cur" in js and "q.delete('note')" in js
    assert "note-main" not in js and "/api/notes/main" not in js
