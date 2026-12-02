"""R602: install.sh fetches a prebuilt aurora-rs from the release (this version's first, then the latest),
checks it against its .sha256, and refuses one that does not match."""
import functools
import hashlib
import http.server
import io
import platform
import re
import subprocess
import sys
import tarfile
import threading
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
TARGETS = {("Linux", "x86_64"): "x86_64-unknown-linux-gnu", ("Linux", "aarch64"): "aarch64-unknown-linux-gnu",
           ("Darwin", "arm64"): "aarch64-apple-darwin", ("Darwin", "x86_64"): "x86_64-apple-darwin"}
TARGET = TARGETS.get((platform.system(), platform.machine()))
pytestmark = pytest.mark.skipif(TARGET is None or sys.platform == "win32", reason="no prebuilt target for this machine")


def _fetch_core_fn() -> str:
    text = (ROOT / "install.sh").read_text()
    return re.search(r"^fetch_core\(\) \{.*?^\}$", text, re.S | re.M).group(0)


def _tarball(content: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("aurora-rs")
        info.size, info.mode = len(content), 0o755
        tf.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def _serve(root: Path):
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(root))
    handler.log_message = lambda *a: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def _publish(where: Path, content: bytes, sha: str | None = None):
    where.mkdir(parents=True, exist_ok=True)
    tb = _tarball(content)
    name = f"aurora-rs-{TARGET}.tar.gz"
    (where / name).write_bytes(tb)
    (where / f"{name}.sha256").write_text(f"{sha or hashlib.sha256(tb).hexdigest()}  {name}\n")


def _run(tmp_path, srv) -> tuple[int, Path]:
    work = tmp_path / "checkout"
    (work / ".venv" / "bin").mkdir(parents=True, exist_ok=True)
    py = work / ".venv" / "bin" / "python"
    py.write_text("#!/bin/sh\necho 9.9.9\n")
    py.chmod(0o755)
    script = _fetch_core_fn() + "\nfetch_core\n"
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    r = subprocess.run(["bash", "-c", script], cwd=work, env={"PATH": "/usr/bin:/bin", "AURORA_RELEASES_URL": url},
                       capture_output=True, text=True, timeout=60)
    return r.returncode, work / "target" / "release" / "aurora-rs"


def test_this_versions_release_wins_over_the_latest(tmp_path):
    rel = tmp_path / "rel"
    _publish(rel / "download" / "9.9.9", b"#!/bin/sh\necho mine\n")
    _publish(rel / "latest" / "download", b"#!/bin/sh\necho latest\n")
    srv = _serve(rel)
    try:
        code, exe = _run(tmp_path, srv)
    finally:
        srv.shutdown()
    assert code == 0 and exe.read_bytes() == b"#!/bin/sh\necho mine\n"
    assert exe.stat().st_mode & 0o111


def test_falls_back_to_the_latest_release(tmp_path):
    rel = tmp_path / "rel"
    _publish(rel / "latest" / "download", b"latest")
    srv = _serve(rel)
    try:
        code, exe = _run(tmp_path, srv)
    finally:
        srv.shutdown()
    assert code == 0 and exe.read_bytes() == b"latest"


def test_a_bad_checksum_or_no_release_installs_nothing(tmp_path):
    rel = tmp_path / "rel"
    _publish(rel / "latest" / "download", b"tampered", sha="0" * 64)
    srv = _serve(rel)
    try:
        code, exe = _run(tmp_path, srv)
    finally:
        srv.shutdown()
    assert code != 0 and not exe.exists()
    srv = _serve(tmp_path / "empty")
    (tmp_path / "empty").mkdir()
    try:
        code, exe = _run(tmp_path, srv)
    finally:
        srv.shutdown()
    assert code != 0 and not exe.exists()


def test_a_checkout_not_cloned_from_github_downloads_nothing(tmp_path):
    work = tmp_path / "checkout"
    work.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=work, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://git.example.com/me/Aurora.git"], cwd=work, check=True)
    r = subprocess.run(["bash", "-c", _fetch_core_fn() + "\nfetch_core\n"], cwd=work,
                       env={"PATH": "/usr/bin:/bin"}, capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and not (work / "target").exists()
