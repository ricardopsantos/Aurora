"""R584: the startup header and /status name the core the turns run on; a debug build, one older than the sources or
a missing aurora-rs is a warning."""
import stat

from aurora import rustcore, ui
from tests.test_core import _FEQuiet, _mk_engine


def _fake_rs(path, version="9.9.9"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho 'aurora-rs {version}'\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_release_binary_is_named_with_version_and_protocol(tmp_path, monkeypatch):
    e = _mk_engine(tmp_path, monkeypatch)
    exe = _fake_rs(tmp_path / "target" / "release" / "aurora-rs")
    monkeypatch.setenv("AURORA_RS", str(exe))
    text, warn = rustcore.describe(e)
    assert not warn
    assert text.startswith("rust · aurora-rs built ") and text.endswith(f" · aurora-core/1 · {exe}")
    assert "core     " in ui.core_line(e) and str(exe) in ui.core_line(e)


def test_debug_build_is_a_warning(tmp_path, monkeypatch):
    e = _mk_engine(tmp_path, monkeypatch)
    monkeypatch.setenv("AURORA_RS", str(_fake_rs(tmp_path / "target" / "debug" / "aurora-rs")))
    text, warn = rustcore.describe(e)
    assert warn and "debug build" in text and "./install.sh" in text


def test_missing_binary_says_how_to_install_it(tmp_path, monkeypatch):
    e = _mk_engine(tmp_path, monkeypatch)
    monkeypatch.setenv("AURORA_RS", str(tmp_path / "nope"))
    text, warn = rustcore.describe(e)
    assert warn and text.startswith("none — aurora-rs not found") and "install.sh" in text


def test_a_checkout_build_older_than_its_sources_is_a_warning(tmp_path, monkeypatch):
    e = _mk_engine(tmp_path, monkeypatch)
    root = tmp_path / "checkout"
    exe = _fake_rs(root / "target" / "release" / "aurora-rs")
    src = root / "crates" / "aurora-core" / "src" / "lib.rs"
    src.parent.mkdir(parents=True)
    src.write_text("// newer\n")
    import os
    os.utime(exe, (1_000_000, 1_000_000))
    monkeypatch.setattr(rustcore, "__file__", str(root / "aurora" / "rustcore.py"))
    monkeypatch.setenv("AURORA_RS", str(exe))
    text, warn = rustcore.describe(e)
    assert warn and "older than the Rust sources" in text
    os.utime(exe, None)                                   # rebuilt: newer than every source
    assert rustcore.describe(e)[1] is False
