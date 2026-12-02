"""R722, R723, R724: what a start no longer does: import pandas, start an extension host, load httpx."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from aurora import engine
from tests.test_rust_compat_r482 import _Model, _run, _setup, _sse, _tool_call, aurora_rs  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
EXT = '''import os
open(os.path.join({mark!r}, str(os.getpid())), "w").close()
SPEC = [{{"name": "{name}", "description": "d", "parameters": {{"type": "object", "properties": {{}}}}}}]
RUNNERS = {{"{name}": lambda **_: "ran"}}
'''


def test_modules_are_found_without_importing_them(tmp_path, monkeypatch):
    (tmp_path / "noisy.py").write_text("raise SystemExit(9)")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    engine._system_python_has.cache_clear()
    assert engine._system_python_has("noisy", "json") and not engine._system_python_has("json", "no_such_module_x")
    engine._system_python_has.cache_clear()


def test_starting_does_not_load_the_http_library():
    p = subprocess.run([sys.executable, "-c", "import sys, aurora.engine, aurora.extensions_bundled.web_extension; print('httpx' in sys.modules)"],
                       cwd=ROOT, capture_output=True, text=True)
    assert p.stdout.strip() == "False", p.stderr


@pytest.fixture
def box(tmp_path):
    marks = tmp_path / "marks"
    marks.mkdir()
    home, work, cfg, env = _setup(tmp_path, "http://x")
    (home / "extensions").mkdir()

    def write(name="one", more=""):
        (home / "extensions" / "e.py").write_text(EXT.format(mark=str(marks), name=name) + more)

    def go(exe, *replies):
        m = _Model([*replies, _sse({"content": "ok"})])
        try:
            cfg.write_text(__import__("re").sub(r"base_url: \S+", "base_url: " + m.url, cfg.read_text()))
            before = len(list(marks.iterdir()))
            p = _run([exe, "-t", "go", "--yes"], env, work)
            assert p.returncode == 0, p.stderr
            names = [t["function"]["name"] for t in m.requests[0]["tools"]]
            return names, len(list(marks.iterdir())) - before, [json.loads(ln).get("output") for f in (home / "sessions").glob("*.jsonl") for ln in f.read_text().splitlines()
                                                                                 if '"event": "tool"' in ln]
        finally:
            m.close()
    return home, cfg, write, go


def test_known_tools_start_no_host_until_called(aurora_rs, box):  # noqa: F811
    home, _cfg, write, go = box
    write()
    first = go(aurora_rs)
    again = go(aurora_rs)
    assert first[1] == 1 and again[1] == 0 and again[0] == first[0] and "one" in again[0] and "web_fetch" in again[0]
    used = go(aurora_rs, _tool_call("one", {}))
    assert used[1] == 1 and used[2] == ["ran"]


def test_a_changed_file_is_listed_again(aurora_rs, box):  # noqa: F811
    _home, _cfg, write, go = box
    write()
    go(aurora_rs)
    write("other")
    names, started, _ = go(aurora_rs)
    assert started == 1 and "other" in names and "one" not in names


@pytest.mark.parametrize("more", ["def register(engine):\n    return [], {}\n", "SPEC.append('odd')\n"])
def test_tools_made_up_when_loading_or_with_a_warning_are_not_remembered(aurora_rs, box, more):  # noqa: F811
    _home, _cfg, write, go = box
    write(more=more)
    assert go(aurora_rs)[1] == 1 and go(aurora_rs)[1] == 1


def test_a_setting_that_changes_the_tools_counts(aurora_rs, box):  # noqa: F811
    _home, cfg, write, go = box
    write()
    go(aurora_rs)
    cfg.write_text(cfg.read_text().replace("runtime:\n", "runtime:\n  web_search: false\n"))
    assert "web_fetch" not in go(aurora_rs)[0]


def test_a_broken_list_is_asked_for_again(aurora_rs, box):  # noqa: F811
    home, _cfg, write, go = box
    write()
    go(aurora_rs)
    files = list((home / "cache" / "extension-tools").iterdir())
    assert len(files) == 2 and all(isinstance(json.loads(f.read_text()), list) for f in files)
    for f in files:
        f.write_text("[{")
    names, started, _ = go(aurora_rs)
    assert started == 1 and "one" in names


@pytest.mark.parametrize("status,ok", [(200, True), (302, False), (401, False), (500, False)])
def test_a_local_probe_needs_no_httpx(status, ok):
    code = f"""
import http.server, sys, threading, os
for k in list(os.environ):
    if k.lower().endswith('_proxy'): del os.environ[k]
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        b = b'{{"default_generation_settings": {{"n_ctx": 4096}}}}'
        self.send_response({status}); self.send_header('Content-Length', str(len(b))); self.end_headers(); self.wfile.write(b)
s = http.server.ThreadingHTTPServer(('127.0.0.1', 0), H); threading.Thread(target=s.serve_forever, daemon=True).start()
from aurora.providers import make_provider
p = make_provider('local', {{'type': 'openai', 'base_url': f'http://127.0.0.1:{{s.server_port}}/v1'}}, 5)
print(p._probe(p.base_url), p.live_context_limit('local') if {ok} else '-', 'httpx' in sys.modules)
"""
    p = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert p.stdout.split() == [str(ok), "4096" if ok else "-", "False"], p.stderr


def test_a_proxy_or_https_keeps_httpx(monkeypatch):
    from aurora.providers import make_provider
    seen = []
    p = make_provider("local", {"type": "openai", "base_url": "https://127.0.0.1:9/v1"}, 5)
    monkeypatch.setattr(p, "_client_for", lambda u: seen.append(u) or (_ for _ in ()).throw(OSError()))
    assert not p._probe("https://127.0.0.1:9/v1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    assert not p._probe("http://127.0.0.1:9/v1")
    assert len(seen) == 2
