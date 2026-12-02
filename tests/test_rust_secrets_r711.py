"""R711: one secret contract: same answer from both scanners, and a scan that failed never reads as clean."""
import pytest

from aurora import recall, rustcore, secrets, service, turncore
from tests import pysecrets, secret_corpus as corpus
from tests.test_rust_compat_r482 import aurora_rs  # noqa: F401


@pytest.fixture
def live(aurora_rs, monkeypatch):  # noqa: F811
    monkeypatch.setenv("AURORA_RS", aurora_rs)
    rustcore._scanner = None
    yield
    if rustcore._scanner:
        rustcore._scanner[1].kill()
        rustcore._scanner[1].wait()
    rustcore._scanner = None


def test_both_scanners_agree(live):
    for t in corpus.TEXTS + corpus.MUST_FIND + corpus.MUST_IGNORE:
        got, want = secrets.scan(t), pysecrets.scan(t)
        assert [(m.kind, m.start, m.end) for m in got] == [(m.kind, m.start, m.end) for m in want], ascii(t)
        assert secrets.redact(t, got) == pysecrets.redact(t, want), ascii(t)


def test_found_and_ignored(live):
    for t in corpus.MUST_FIND:
        assert secrets.scan(t), ascii(t)
    for t in corpus.MUST_IGNORE:
        assert not secrets.scan(t), ascii(t)


def test_after_an_interrupted_scan_the_next_text_gets_its_own_answer(live):
    secrets.scan("warm")
    proc = rustcore._scanner[1]
    real = proc.stdout

    class Interrupted:
        def readline(self):
            raise KeyboardInterrupt
    proc.stdout = Interrupted()
    try:
        with pytest.raises(KeyboardInterrupt):
            secrets.scan("harmless")
    finally:
        proc.stdout = real
    assert secrets.scan(corpus.TOKEN)


BAD = ["{}", "null", "[]x", '"x"', '[["k",5,2]]', '[["k",0,9999]]', '[["k",-3,-1]]', '[["k","0","1"]]', '[["k",0,9],["k",3,12]]', ""]


@pytest.mark.parametrize("answer", BAD)
def test_an_unreadable_answer_is_not_clean(tmp_path, monkeypatch, answer):
    exe = tmp_path / "rs"
    exe.write_text(f"#!/bin/sh\nwhile read x; do echo '{answer}'; done\n")
    exe.chmod(0o755)
    monkeypatch.setenv("AURORA_RS", str(exe))
    monkeypatch.setattr(rustcore, "_scanner", None)
    with pytest.raises(turncore.CoreUnavailable):
        secrets.scan("x" * 20)


def test_a_hung_scanner_is_killed(tmp_path, monkeypatch):
    exe = tmp_path / "rs"
    exe.write_text("#!/bin/sh\nexec sleep 60\n")
    exe.chmod(0o755)
    monkeypatch.setenv("AURORA_RS", str(exe))
    monkeypatch.setattr(rustcore, "_scanner", None)
    monkeypatch.setattr(rustcore, "_SCAN_TIMEOUT_S", .3)
    with pytest.raises(turncore.CoreUnavailable):
        secrets.scan("hello")


@pytest.mark.parametrize("call", [service.has_secret, service.redact, recall._clean])
def test_no_caller_takes_a_failed_scan_for_clean(tmp_path, monkeypatch, call):
    monkeypatch.setenv("AURORA_RS", str(tmp_path / "nope"))
    with pytest.raises(turncore.CoreUnavailable):
        call("hello")
