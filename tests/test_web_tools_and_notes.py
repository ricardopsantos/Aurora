"""Document tools, HTML previews and note links: the tools hint names only what is installed, install.sh offers the
missing tools and seeds a built-in skill once, HTML files carry their workspace pictures, notes show a token
estimate, and the address bar names the open note (`/?notes=<id>`)."""
import base64
import subprocess
import urllib.request
from pathlib import Path

from tests.test_web import TOKEN, app, call  # noqa: F401  (fixture)

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "aurora/web"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=")


# ── tools hint ───────────────────────────────────────────────────────────────

def _hint(monkeypatch, have=(), py=False, mac=()):
    from aurora import engine
    monkeypatch.setattr(engine, "_find", lambda *names: next((n for n in names if n in have), None))
    monkeypatch.setattr(engine, "_system_python_has", lambda *m: py)
    monkeypatch.setattr(engine.os.path, "exists", lambda p: p in mac)
    return engine._converters_hint()


def test_hint_is_empty_without_tools(monkeypatch):
    assert _hint(monkeypatch) == ""


def test_hint_names_only_installed_tools(monkeypatch):
    h = _hint(monkeypatch, have={"soffice", "chromium", "qpdf", "exiftool"})
    assert h.startswith("\nTools: ")
    assert 'soffice --headless --convert-to pdf' in h and "qpdf IN.pdf" in h and 'exiftool "FILE"' in h
    assert "pandoc" not in h and "ffmpeg" not in h and "qrencode" not in h and "Excel" not in h


def test_hint_html_uses_a_browser_that_runs_inside_aurora(monkeypatch):
    h = _hint(monkeypatch, have={"chromium"})
    # Aurora's sandbox: chromium needs its own sandbox off and a writable profile, or it fails
    assert "--no-sandbox" in h and "--user-data-dir=/tmp/aurora-chrome" in h and "not LibreOffice" in h


def test_hint_finds_mac_apps_and_python_libraries(monkeypatch):
    from aurora import engine
    h = _hint(monkeypatch, py=True, mac={engine._MAC_APPS["soffice"], engine._MAC_APPS["chrome"]})
    assert '"/Applications/LibreOffice.app/Contents/MacOS/soffice"' in h and "Google Chrome" in h
    assert "pandas + openpyxl" in h


def test_hint_is_part_of_the_system_prompt(monkeypatch):
    from aurora import engine
    monkeypatch.setattr(engine, "_converters_hint", lambda: "\nTools: X")
    assert engine._base_system().endswith("\nTools: X")


# ── install.sh ───────────────────────────────────────────────────────────────

def test_install_sh_offers_tools_and_seeds_skills():
    sh = (ROOT / "install.sh").read_text()
    assert subprocess.run(["bash", "-n", str(ROOT / "install.sh")]).returncode == 0
    for pkg in ("libreoffice", "chromium", "libimage-exiftool-perl", "pandoc", "imagemagick", "qpdf", "ocrmypdf",
                "ffmpeg", "qrencode", "python3-pandas python3-openpyxl"):
        assert pkg in sh, pkg
    assert "[y/N]" in sh and "offer_tools\n" in sh          # asked, default no
    assert "notes.seed_defaults()" in sh


def test_install_sh_tool_offer_skips_installed_and_asks_for_the_rest(tmp_path):
    """The offer function alone, with an empty PATH: every tool is missing, each answered "n", nothing installed."""
    sh = (ROOT / "install.sh").read_text()
    fn = sh[sh.index("offer_tools() {"):sh.index("\noffer_tools\n")]
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/apt-get").write_text("#!/bin/sh\necho APT \"$@\"\n"); (tmp_path / "bin/apt-get").chmod(0o755)
    (tmp_path / "bin/sudo").write_text("#!/bin/sh\n\"$@\"\n"); (tmp_path / "bin/sudo").chmod(0o755)
    (tmp_path / "bin/exiftool").write_text("#!/bin/sh\n"); (tmp_path / "bin/exiftool").chmod(0o755)
    script = tmp_path / "t.sh"
    script.write_text("set -euo pipefail\n" + fn + "\noffer_tools\n")
    answers = "n\n" * 20
    r = subprocess.run(["/bin/bash", str(script)], input=answers, capture_output=True, text=True,
                       env={"PATH": str(tmp_path / "bin"), "HOME": str(tmp_path)})
    assert r.returncode == 0, r.stderr
    assert "Optional tools Aurora can use" in r.stdout and "APT" not in r.stdout
    # a yes installs that one tool (the first offered is LibreOffice)
    r = subprocess.run(["/bin/bash", str(script)], input="y\n" + answers, capture_output=True, text=True,
                       env={"PATH": str(tmp_path / "bin"), "HOME": str(tmp_path)})
    assert r.returncode == 0 and "APT install -y libreoffice" in r.stdout and r.stdout.count("APT") == 1


# ── built-in skill ───────────────────────────────────────────────────────────

def test_seed_defaults_once_and_never_over_existing_notes(tmp_path, monkeypatch):
    monkeypatch.setenv("AURORA_HOME", str(tmp_path / "h"))
    from aurora.web import notes
    assert notes.seed_defaults() == len(notes.DEFAULT_SKILLS) >= 1
    first = notes.listing()
    assert [n["type"] for n in first] == ["skills"] * len(first) and first[0]["title"] == "Convert files"
    assert "sendmail" not in notes.get(first[0]["id"])["text"]   # nothing personal in a public default
    assert notes.seed_defaults() == 0                            # a reinstall adds nothing
    notes.delete(first[0]["id"])
    assert notes.seed_defaults() == 0 and notes.listing() == []  # a deleted default stays deleted


def test_seed_defaults_leaves_a_used_aurora_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("AURORA_HOME", str(tmp_path / "h"))
    from aurora.web import notes
    notes.create("mine", "x")
    assert notes.seed_defaults() == 0 and [n["title"] for n in notes.listing()] == ["mine"]


# ── token estimates ──────────────────────────────────────────────────────────

def test_notes_listing_carries_a_token_estimate(app):
    small = call(app, "/api/notes/create", {"title": "s", "text": "x" * 40, "type": "skills"})[1]["id"]
    big = call(app, "/api/notes/create", {"title": "b", "text": "y" * 4000, "type": "skills"})[1]["id"]
    got = {n["id"]: n["tokens"] for n in call(app, "/api/notes?type=skills")[1]["notes"]}
    assert got[small] == (40 + 1) // 4 and got[big] == (4000 + 1) // 4


def test_notes_ui_shows_tokens_per_tab():
    js = (WEB / "app.js").read_text()
    assert "ktok(n.tokens)" not in js                                     # R677: not on each note, only on the tab
    assert "tab.replaceChildren(NTYPES[ntype], c)" in js and "c.className = 'tok'" in js
    assert "#note-tabs .tab{white-space:nowrap}" in (WEB / "index_v2.html").read_text()


# ── ?notes=<id> ──────────────────────────────────────────────────────────────

def test_address_bar_names_the_open_note():
    js = (WEB / "app.js").read_text()
    assert "noteInAddress(id);   // `/?notes=<id>`" in js                  # opening a note
    assert "cur = null; noteInAddress(''); show(false)" in js              # Back
    assert "cur = null; noteInAddress(''); panelGone(dlg)" in js           # closing Notes
    assert "get('notes')" in js and "/^[0-9a-f]{12}$/.test(linkNotes)" in js
    # `?note=` (load skills into a chat) is a different link and is left as it was
    assert "get('note')" in js


# ── HTML files ───────────────────────────────────────────────────────────────

def _raw(app, path):
    req = urllib.request.Request(app.base + path, headers={"Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.read()


def test_html_download_carries_workspace_pictures_only(app, tmp_path):
    from aurora.web import attach
    pic = attach.folder("input") / "logo.png"; pic.parent.mkdir(parents=True, exist_ok=True); pic.write_bytes(PNG)
    outside = tmp_path / "secret.png"; outside.write_bytes(PNG)
    out = attach.folder("outputs"); out.mkdir(parents=True, exist_ok=True)
    (out / "page.html").write_text(f'<img src="{pic}"><img src="{outside}"><img src="/etc/hostname"><img src="{pic}x">')
    body = _raw(app, "/api/files/file?kind=outputs&name=page.html").decode()
    assert body.count("data:image/png;base64,") == 1 and str(pic) not in body.split('"')[1]
    assert f'src="{outside}"' in body and 'src="/etc/hostname"' in body and f'src="{pic}x"' in body
    assert (out / "page.html").read_text().count("data:") == 0   # the saved file is left as it was


def test_html_preview_is_rendered_in_a_locked_frame():
    js = (WEB / "app.js").read_text()
    assert "['html', '🌐', 'Web page', /\\.html?$/i]" in js
    assert "el.setAttribute('sandbox', 'allow-popups')" in js        # no scripts, no same-origin: cannot read the token
    assert "allow-same-origin" not in js and "allow-scripts" not in js
    assert 'id="pv-src" hidden>Source</button>' in (WEB / "index_v2.html").read_text()


# ── model menu ───────────────────────────────────────────────────────────────

def test_model_menu_rows_have_a_name_line_and_a_detail_line():
    js = (WEB / "app.js").read_text()
    assert "b.className = 'mm' + (m.current ? ' cur' : '')" in js
    assert "m.model.slice(slash + 1)" in js and "m.model.slice(0, slash)" in js   # maker moves to the detail line
    assert "#model-menu .mm .nm{white-space:nowrap" in js
