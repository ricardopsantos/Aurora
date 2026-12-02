"""One turn on the Rust core for tests that hold only a provider object, a history and callbacks (R507)."""
import json
import tempfile
from pathlib import Path

from aurora import rustcore

made: list = []          # engines whose core the conftest closes after each test


class _Stats:
    limit = 0


class _Log:
    def log(self, *a, **k):
        pass


class _Engine:
    """What rustcore.run_turn needs from an engine; the caller's provider object is bridged."""

    def __init__(self, cfg, provider, messages, system, max_iterations):
        self.config_path, self.messages, self.system, self.max_iterations = str(cfg), messages, system, max_iterations
        self.runtime, self.compactions, self.session = {}, 0, _Log()
        self._provider_for = lambda *a, **k: provider

    def context_stats(self):
        return _Stats()


def write_config(model, redact) -> Path:
    cfg = Path(tempfile.mkdtemp(prefix="aurora-loop-")) / "config.yaml"
    cfg.write_text("providers:\n  p:\n    type: openai\n    base_url: http://127.0.0.1:9/v1\n"
                   f"models:\n  - provider: p\n    model: {json.dumps(model or 'm')}\n    tools: true\n"
                   f"runtime:\n  sandbox: off\n  redact_secrets: {'true' if redact else 'false'}\n", encoding="utf-8")
    return cfg


def run_turn(provider, model, messages, system, cb, max_iterations, tools_enabled):
    e = _Engine(write_config(model, cb.secret_challenge is not None), provider, messages, system, max_iterations)
    made.append(e)
    return rustcore.run_turn(e, provider, model or "m", cb, tools_enabled)


class _Summaries:
    """`provider`, with the core's compaction requests (R706) answered by `fn(cancel=…)`."""
    def __init__(self, provider, fn):
        self._p, self._fn = provider, fn

    def __getattr__(self, name):
        return getattr(self._p, name)

    def turn(self, model, messages, system, tools, on_text, cancel):
        from aurora.providers.base import TurnResult
        if len(messages) == 1 and str(messages[0].get("content", "")).startswith("Summarize this conversation"):
            return TurnResult(text=self._fn(cancel=cancel), stop_reason="end")
        return self._p.turn(model, messages, system, tools, on_text, cancel)


def summaries(monkeypatch, engine, fn):
    real = engine._provider_for
    monkeypatch.setattr(engine, "_provider_for", lambda *a, **k: _Summaries(real(*a, **k), fn))
