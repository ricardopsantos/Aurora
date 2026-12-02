"""Shared pytest fixtures.

`tools._EXTENSION_SPECS`/`_EXTENSION_RUNNERS` (R119) are process-global
mutable state, set by every `Engine()` construction. Without this, a test
that builds an Engine with extensions configured and forgets to reset them
(or fails before reaching its own cleanup) leaks specs/runners into every
later test that calls `tools.specs()`/`pytools.run_tool()` — flaky failures
that depend on test ORDER, the worst kind to debug. Autouse + session-wide
so every test gets a clean slate on entry and exit, structurally, instead
of relying on each test remembering its own `tools.set_extensions([], {})`
in a `finally`."""

from tests import pytools
import json
import os
from pathlib import Path

import pytest

os.environ.setdefault("AURORA_KEYRING_TIMEOUT", "1")   # R325: never hang a suite

from aurora import tools


@pytest.fixture(autouse=True)
def _reset_extension_registry():
    before = (tools._EXTENSION_SPECS, tools._EXTENSION_RUNNERS)
    yield
    tools._EXTENSION_SPECS, tools._EXTENSION_RUNNERS = before


@pytest.fixture(autouse=True)
def _reset_process_wide_hooks():
    """A web turn wires `keystore._prompter` to the page's ask_secret (which answers ""), and R475 keeps the command
    sandbox in module state: both are per process in real use (web or terminal, never both), so no test may leak
    them. Before this, any web turn that ran ahead of test_core's key-picker test made it fail."""
    from aurora import keystore
    before = keystore._prompter
    sb = (tools._SANDBOX, tools.SANDBOX_WANTED, tools.SANDBOX_PROBLEM)
    yield
    keystore._prompter = before
    tools._SANDBOX, tools.SANDBOX_WANTED, tools.SANDBOX_PROBLEM = sb


@pytest.fixture(autouse=True)
def _reset_web_guard():
    """R450: `WebSession` switches the web path guard on for the process; no test may leak it."""
    from aurora import guard
    guard.WEB = False
    yield
    guard.WEB = False


class _MemoryKeyring:
    """An in-memory stand-in for the `keyring` module, so no test ever reaches
    the machine's real SecretService (which can block on an unlock prompt)."""

    def __init__(self):
        self.store = {}

    def get_password(self, service, name):
        return self.store.get((service, name))

    def set_password(self, service, name, value):
        self.store[(service, name)] = value

    def delete_password(self, service, name):
        self.store.pop((service, name), None)


@pytest.fixture(autouse=True)
def _isolated_keyring(monkeypatch):
    """R325: every test gets a fresh in-memory keyring (tests that need a
    specific fake still install their own over it), and the 'stuck' flag a
    blocked keyring sets never leaks from one test to the next."""
    import sys

    from aurora import keystore
    monkeypatch.setitem(sys.modules, "keyring", _MemoryKeyring())
    monkeypatch.setattr(keystore, "_keyring_stuck", False)
    yield


@pytest.fixture
def box_home_root(tmp_path):
    """Where a command-box test puts its fake home. On macOS the box may write the per-user temp dir
    (pytest's tmp_path lives there), so a home under it would look writable: use a folder under $HOME."""
    import sys
    if sys.platform != "darwin":
        yield tmp_path
        return
    import shutil
    import tempfile
    from pathlib import Path
    d = Path(tempfile.mkdtemp(prefix=".aurora-boxtest-", dir=Path.home())).resolve()
    try:
        yield d
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ── R507: every test's turns run on the Rust core ────────────────────────────────────────────────────────────────────
@pytest.fixture(autouse=True)
def _turns_on_the_rust_core(monkeypatch):
    """An engine built without a config file gets one for its turn, and its provider object is bridged. The bare turns
    of tests/loop.py close their cores here."""
    import shutil as _sh

    from aurora import rustcore
    from tests import loop
    real = rustcore.run_turn
    temp = []

    def run_turn(engine, provider, model, cb, tools_enabled):
        if getattr(engine, "config_path", None):
            return real(engine, provider, model, cb, tools_enabled)
        cfg = loop.write_config(model, cb.secret_challenge is not None)
        temp.append(engine)
        engine.config_path = str(cfg)
        had = "_provider_for" in vars(engine)
        if not had:
            engine._provider_for = lambda *a, **k: provider
        try:
            return real(engine, provider, model or "m", cb, tools_enabled)
        finally:
            engine.config_path = None
            if not had:
                del engine._provider_for
    real_compact = rustcore.compact

    def compact(engine, provider, model, *a):
        if getattr(engine, "config_path", None):
            return real_compact(engine, provider, model, *a)
        engine.config_path = str(loop.write_config(model, False))
        temp.append(engine)
        had = "_provider_for" in vars(engine)
        if not had:
            engine._provider_for = lambda *a, **k: provider
        try:
            return real_compact(engine, provider, model or "m", *a)
        finally:
            engine.config_path = None
            if not had:
                del engine._provider_for
    monkeypatch.setattr(rustcore, "compact", compact)
    monkeypatch.setenv("AURORA_NO_LOCAL_CONFIG", "1")   # the shim's config is complete; never the machine's overlay
    monkeypatch.setattr(rustcore, "run_turn", run_turn)
    yield
    for e in loop.made + temp:
        if getattr(e, "_rust_core", None):
            cfg = e._rust_core.key[0]
            e._rust_core.close()
            if "aurora-loop-" in cfg:
                _sh.rmtree(os.path.dirname(cfg), ignore_errors=True)
    loop.made.clear()


# R507: no test may change the real Aurora home (a test once overwrote the user's allowlist)
def _real_home_state():
    home = Path(os.path.expanduser("~/.aurora"))
    if not home.is_dir():
        return {}
    return {p.name: p.stat().st_mtime_ns for p in (home / "allowlist.yaml", home / "denylist.yaml") if p.is_file()}


_REAL_HOME_AT_START = _real_home_state()


def pytest_sessionfinish(session, exitstatus):
    changed = sorted(k for k, v in _real_home_state().items() if _REAL_HOME_AT_START.get(k) != v)
    if changed:
        print(f"\nFAILED: tests changed the real ~/.aurora: {', '.join(changed)}")
        session.exitstatus = 1


@pytest.fixture(autouse=True, scope="session")
def _wait_without_eval():
    """Playwright polls a string wait_for_function with eval inside the page, which the page's own CSP (R454) refuses.
    Poll with page.evaluate from here instead, so the CSP stays on in every browser test."""
    try:
        from playwright.sync_api import Page, TimeoutError as PWTimeout
    except ImportError:
        yield
        return
    import time
    orig = Page.wait_for_function

    def wait(self, expression, *, arg=None, timeout=None, polling=None):
        end = time.monotonic() + (30_000 if timeout is None else timeout) / 1000
        while True:
            v = self.evaluate(expression, arg)
            if v:
                return v
            if time.monotonic() > end:
                raise PWTimeout(f"wait_for_function: still false: {expression}")
            self.wait_for_timeout(50)
    Page.wait_for_function = wait
    yield
    Page.wait_for_function = orig
