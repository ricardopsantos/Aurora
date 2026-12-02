"""R701: the interface between Aurora and whatever runs a turn's agent loop.

Everything above it (engine, front ends, `service`) talks to `TurnCore` only and never names an implementation; the
one there is today is the Rust core (`rustcore.py`, protocol documents/CORE_PROTOCOL.md). To replace it, write an object
with these methods and return it from `_default()` (or pass it to `use()`, as the tests do). It gets the
engine's history and settings and speaks to the user only through `agent.AgentCallbacks`, so no front end changes.
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from .agent import AgentCallbacks, Turn


class CoreUnavailable(RuntimeError):
    """The core could not take the turn and nothing of it ran."""


@runtime_checkable
class TurnCore(Protocol):
    def run_turn(self, engine, provider, model: str, cb: AgentCallbacks, tools_enabled: bool) -> Turn:
        """Run one user turn: extend `engine.messages` in place, report through `cb`. CoreUnavailable: nothing ran."""

    def compact(self, engine, provider, model: str, limit: int, keep_recent_tokens: int, require_summary: bool,
                notify, cancel) -> dict:
        """R706: fold `engine.messages` in place and log it. {folded, summarized, failure, used}."""

    def scan_secrets(self, text: str) -> list:
        """R707: [(kind, start, end)] of the secrets in `text`. CoreUnavailable: it was not scanned."""

    def describe(self, engine) -> tuple[str, bool]:
        """The `core` line of the startup header and /status, and whether it is a warning."""

    def program(self) -> tuple[str, str]:
        """(path of the program a turn would start, its build: release, debug, installed); ("", "none") without one."""


_chosen: TurnCore | None = None


def use(core: TurnCore | None) -> None:
    """Run turns on `core`; None goes back to the default."""
    global _chosen
    _chosen = core


def _default() -> TurnCore:
    from . import rustcore
    return rustcore


def active() -> TurnCore:
    return _chosen or _default()
