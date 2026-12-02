"""R636: the deep dive's fixes, on both loops where both have them."""
from tests import pytools
import io
import json
import os
import subprocess
import sys
import threading
import urllib.error
import urllib.request
import zipfile

import pytest
import yaml

from aurora import rustcore
from aurora import folders
from aurora.web import attach, export, notes
from tests.test_rust_compat_r482 import (  # noqa: F401
    _Model,
    _run,
    _setup,
    _sse,
    aurora_rs,
)
from tests.test_web import TOKEN, app, call, types, wait_for  # noqa: F401


@pytest.mark.parametrize("core", ["rust", "python"])
def test_an_error_chunk_in_the_stream_is_reported(aurora_rs, tmp_path, core):  # noqa: F811
    model = _Model(['data: {"error": {"code": 502, "message": "upstream died"}}\n\ndata: [DONE]\n\n'] * 4)
    try:
        _home, work, cfg, env = _setup(tmp_path, model.url)
        c = yaml.safe_load(cfg.read_text())
        c.setdefault("runtime", {})["core"] = core
        cfg.write_text(yaml.safe_dump(c))
        env["AURORA_RS"] = aurora_rs
        p = _run([sys.executable, "-m", "aurora", "-t", "hello"], env, work)
        assert p.returncode != 0 and "upstream died" in p.stdout + p.stderr, p.stdout + p.stderr
    finally:
        model.close()


def test_the_core_leaves_when_stdin_ends(aurora_rs, tmp_path):  # noqa: F811
    model = _Model([_sse({"content": "x"})])
    try:
        _home, work, cfg, env = _setup(tmp_path, model.url)
        name = yaml.safe_load(cfg.read_text())["models"][0]["model"]
        p = subprocess.Popen([aurora_rs, "--core", "--provider-bridge", "--config", str(cfg), "--model", name], env=env, cwd=work,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        assert json.loads(p.stdout.readline())["ev"] == "ready"
        p.stdin.write(json.dumps({"op": "turn", "messages": [{"role": "user", "content": "go"}], "prompt": "go"}) + "\n")
        p.stdin.flush()
        while json.loads(p.stdout.readline())["ev"] != "provider":
            pass
        p.stdin.close()                # mid-request: nobody will answer
        assert p.wait(timeout=10) == 0
    finally:
        model.close()


def test_an_error_after_the_turn_started_never_runs_it_twice(monkeypatch):
    from aurora.engine import Engine
    ran = []

    def boom(*a):
        ran.append(1)
        raise OSError("disk full")
    monkeypatch.setattr(rustcore, "run_turn", boom)
    with pytest.raises(OSError):
        Engine._loop(object.__new__(Engine), None, "m", None, True, None)
    assert ran == [1]


def test_crlf_anchor_python(tmp_path):
    f = tmp_path / "w.txt"
    f.write_bytes(b"a\r\nb\r\n")
    assert pytools.edit_file(str(f), "a\r\nb", "c\r\nd").startswith("[edited")
    assert f.read_bytes() == b"c\r\nd\r\n"


def _raw(app, path, body: bytes):
    r = urllib.request.Request(app.base + path, body, {"Authorization": "Bearer " + TOKEN, "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as x:
            return x.status, json.loads(x.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_odd_requests_get_an_answer(app, monkeypatch):  # noqa: F811
    assert _raw(app, "/api/notes/create", b'{"a":' * 100_000)[0] == 400
    code, d = _raw(app, "/api/notes/create", b'{"title": "t", "text": "half \\ud83d emoji"}')
    assert code == 200 and notes.get(d["id"])["text"] == "half � emoji"
    monkeypatch.setattr(notes, "create", lambda *a, **k: 1 / 0)
    assert _raw(app, "/api/notes/create", b'{"title": "t", "text": "x"}') == (500, {"error": "server error: ZeroDivisionError"})
    app.s.emit("notify", text="\ud83d")             # a poisoned event must not end every stream
    from aurora.web import server
    assert b"data: " in server._event_bytes(("b",), app.s.events[-1])


def test_a_waiting_message_survives_new_chat(app):  # noqa: F811
    s, gate = app.s, threading.Event()
    real = s.engine.reset

    def slow(**kw):
        gate.wait(5)
        real(**kw)
    s.engine.reset = slow
    t = threading.Thread(target=s.new_chat)
    t.start()
    assert wait_for(lambda: s.busy)
    assert s.send("waiting one")[0]
    gate.set()
    t.join(5)
    assert wait_for(lambda: not s.busy)
    ev = [(e["type"], e.get("text")) for e in s.events]
    assert ev.index(("user", "waiting one")) > max(i for i, e in enumerate(ev) if e[0] == "reset")


def test_a_failing_note_never_leaves_the_session_busy(app, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app.s, "_attach_notes", lambda *a: 1 / 0)
    assert call(app, "/api/send", {"text": "hi"})[0] == 200
    assert wait_for(lambda: "done" in types(app) and not app.s.busy)


def test_hand_edited_files(app):  # noqa: F811
    folders._file().write_text('{"hidden": null, "folders": null, "titles": 3}')
    assert folders.view()["hidden"] == [] and folders.view()["folders"] == []
    nid = call(app, "/api/notes/create", {"title": "n", "text": "x"})[1]["id"]
    (notes._dir() / f"{nid}.txt").write_bytes(b"caf\xe9")
    assert notes.get(nid)["text"] == "caf�"


def test_exports_do_not_publish_attached_files():
    t = "[Note: N]\nnbody\n[End of note]\n\n[File: f.txt]\nfbody\n[End of file]\n\nhello"
    assert export._without_notes(t) == "📝 N · 📎 f.txt\nhello"
    assert "deep" in export.markdown(">" * 3000 + " deep")


def test_documents():
    b = io.BytesIO()
    ns = 'xmlns="http://x" xmlns:r="http://r"'
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {ns}><sheets><sheet name="First" r:id="a"/><sheet name="Second" r:id="b"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<R><x Id="a" Target="worksheets/sheet2.xml"/><x Id="b" Target="worksheets/sheet1.xml"/></R>')
        for n in (1, 2):
            z.writestr(f"xl/worksheets/sheet{n}.xml", f'<s><row><c r="A1"><v>{n}</v></c><c r="D1"><v>4</v></c></row></s>')
    out = attach._xlsx(b.getvalue())
    assert "--- sheet Second ---\n1\t\t\t4" in out and "--- sheet First ---\n2\t\t\t4" in out
    assert attach._rtf(rb"{\rtf1\pard caf\'E9 \u8364?\par x}").strip() == "café €\nx"


def test_the_box_check_leaves_nothing_behind(tmp_path):
    from aurora import sandbox
    if not sandbox.platform_tool():
        pytest.skip("no box here")
    p = sandbox.Policy(home=os.path.expanduser("~"), aurora_home=str(tmp_path), network=True, writable=[], hide=[])
    sandbox._probe(p)
    assert not list((tmp_path / "sandbox" / "tmp").glob("aurora-sbx-*"))
