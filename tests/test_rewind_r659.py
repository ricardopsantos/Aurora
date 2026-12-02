"""R659: a file or a file name that is not UTF-8 does not break What changed, Undo or Rewind."""
import os
import sys

import pytest

from aurora import rewind


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setenv("AURORA_HOME", str(tmp_path / "home"))
    w = tmp_path / "work"
    w.mkdir()
    (w / "latin.txt").write_bytes(b"caf\xe9 one\n")
    return w


def test_r659_diff_of_a_file_that_is_not_utf8(work):
    base = rewind.checkpoint("first", cwd=str(work))
    (work / "latin.txt").write_bytes(b"caf\xe9 two\n")
    (work / "plain.txt").write_text("olá\n", encoding="utf-8")
    for d in (rewind.diff_since(base, cwd=str(work)), rewind.undo_diff(cwd=str(work))):
        assert "diff error" not in d and "+caf� two" in d and "+olá" in d
        d.encode("utf-8")                       # can be sent to the page
    kind, paths = rewind.undo_preview(cwd=str(work))
    assert kind == "uncommitted" and set(paths) == {"latin.txt", "plain.txt"}
    assert "fail" not in rewind.undo(cwd=str(work))
    assert (work / "latin.txt").read_bytes() == b"caf\xe9 one\n" and not (work / "plain.txt").exists()


@pytest.mark.skipif(sys.platform != "linux", reason="macOS refuses such a name")
def test_r659_a_name_that_is_not_utf8(work, monkeypatch):
    base = rewind.checkpoint("first", cwd=str(work))
    bad = os.fsencode(str(work)) + b"/bad\xff.bin"
    with open(bad, "wb") as f:
        f.write(b"x" * 64)
    monkeypatch.setattr(rewind, "MAX_CHECKPOINT_FILE_BYTES", 32)     # also the large-file path, which hands the name back to git
    (work / "latin.txt").write_text("changed\n")
    assert rewind.checkpoint("second", cwd=str(work))
    d = rewind.diff_since(base, cwd=str(work))
    assert "diff error" not in d and "+changed" in d
    d.encode("utf-8")
    kind, paths = rewind.undo_preview(cwd=str(work))
    assert kind != "error", paths
