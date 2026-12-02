"""R654: auto-compact with no summary cuts history short only when the next request would not fit."""
import dataclasses

import pytest

from aurora.providers.base import ProviderError, TurnResult
from tests.test_web import app  # noqa: F401

TALK = [{"role": "user" if i % 2 == 0 else "assistant", "content": "x" * 400} for i in range(6)]


class _Prov:
    def __init__(self, answer):
        self.answer = answer

    def turn(self, *a, **k):
        if isinstance(self.answer, Exception):
            raise self.answer
        return TurnResult(text=self.answer, stop_reason="stop")

    def assistant_message(self, r):
        return {"role": "assistant", "content": r.text}


class FE:
    def __init__(self):
        self.said = []

    def notify(self, text):
        self.said.append(text)


@pytest.mark.parametrize("answer", [ProviderError("down"), ""])
@pytest.mark.parametrize("pct,clipped", [(85, False), (94, False), (95, True), (120, True)])
@pytest.mark.parametrize("hook", ["_maybe_auto_compact"])
def test_r654_no_summary(app, monkeypatch, hook, pct, clipped, answer):  # noqa: F811
    e, fe = app.e, FE()
    real = e.context_stats
    monkeypatch.setattr(e, "_provider_for", lambda *a, **k: _Prov(answer))
    monkeypatch.setattr(e, "_context_limit_nonblocking", lambda *a: 1000)
    monkeypatch.setattr(e, "context_stats", lambda: dataclasses.replace(real(), used=pct * 10, limit=1000))
    e.auto_compact, e.auto_compact_threshold_pct, e.compact_keep_recent_tokens = True, 80, 50
    e.messages[:] = [dict(m) for m in TALK]
    getattr(e, hook)(fe)
    assert (e.messages == TALK) is not clipped
    said = " | ".join(fe.said)
    assert ("were cut short" if clipped else "nothing was removed") in said and "folded" not in said


def test_r654_with_a_summary_nothing_changes(app, monkeypatch):  # noqa: F811
    e, fe = app.e, FE()
    real = e.context_stats
    monkeypatch.setattr(e, "_provider_for", lambda *a, **k: _Prov("SUMMARY"))
    monkeypatch.setattr(e, "context_stats", lambda: dataclasses.replace(real(), used=850, limit=1000))
    e.auto_compact, e.compact_keep_recent_tokens = True, 50
    e.messages[:] = [dict(m) for m in TALK]
    e._maybe_auto_compact(fe)
    assert "SUMMARY" in e.messages[0]["content"] and "folded" in " ".join(fe.said)
