"""R499: run a turn's agent loop in the Rust core (`aurora-rs --core`).

`Engine.send` keeps everything around a turn
in Python: the prompt's secret check, budgets, compaction before the prompt,
the user and assistant records, costs and the front end. Only the loop moves to
Rust: model requests, tool calls, approvals, checkpoints and extensions. The
front ends (TUI, classic REPL, web page) are unchanged because they talk to the
same `Frontend` callbacks. Protocol `aurora-core/1` (documents/CORE_PROTOCOL.md):
one JSON object per line on the core's stdin and stdout.

On the web page the core starts with `--web` (R500): the path guard (R450) on
and commands boxed unless `sandbox: off` (R475), as Python's web mode does.
The page's own approval rules (web denylist, auto-approve) stay in its
front end, which answers the core's approval requests.

There is no other loop: without `aurora-rs` (or with one older than this Aurora) a turn fails with the install hint.
A core that dies mid-turn ends that turn with a notice; the next turn starts a new one.
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import re
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from pathlib import Path

from . import agent, approve
from .paths import write_text_atomic
from .turncore import CoreUnavailable

PROTOCOL = "aurora-core/1"
_POLL_S = 0.1
_ASKS = {"approve", "continue", "secret", "budget", "plan", "steer", "provider"}       # R713: each needs an answer
_KNOWN = _ASKS | {"event", "log", "error", "done"}
_MAX_LINE = 256 * 1024 * 1024      # R705: the longest message either side accepts
_CANCEL_GRACE_S = 15.0      # R703: silence after a cancel before the core is killed (it stops commands in that time)


def binary() -> str | None:
    """`AURORA_RS`, else `aurora-rs` on PATH, else this checkout's build."""
    env = os.environ.get("AURORA_RS")
    if env:
        return env if os.access(env, os.X_OK) else None
    found = shutil.which("aurora-rs")
    if found:
        return found
    root = Path(__file__).resolve().parent.parent
    for kind in ("release", "debug"):
        p = root / "target" / kind / "aurora-rs"
        if os.access(p, os.X_OK):
            return str(p)
    return None


_VERSIONS: dict = {}


def build_kind(exe: str) -> str:
    """"debug" for a cargo debug build (several times slower), else "release"."""
    return "debug" if f"{os.sep}debug{os.sep}" in os.path.abspath(exe) else "release"


def program() -> tuple[str, str]:
    """TurnCore.program: what /health reports."""
    exe = binary() or ""
    return exe, "release" if "/release/" in exe else "debug" if "/debug/" in exe else "installed" if exe else "none"


def describe(engine) -> tuple[str, bool]:
    """R584: the startup and /status line naming the core turns run on, and whether it is a warning.
    No core, a retired `core: python`, a debug build or one older than the sources is a warning."""
    exe = binary()
    if exe is None:
        return f"none — {INSTALL_HINT}", True
    try:
        built = os.stat(exe).st_mtime
    except OSError:
        built = 0.0
    line = f"rust · aurora-rs built {time.strftime('%Y-%m-%d %H:%M', time.localtime(built))} · {PROTOCOL} · {exe}"
    asked = [n for n, v in (("AURORA_CORE=python", os.environ.get("AURORA_CORE")),
                            ("runtime.core: python", (getattr(engine, "runtime", None) or {}).get("core"))) if v == "python"]
    if asked:                             # R700
        return line + f" — {asked[0]} is ignored: there is no Python loop any more", True
    if build_kind(exe) == "debug":
        return line + " — a debug build (slow): ./install.sh builds the release one", True
    if _older_than_sources(exe, built):
        return line + " — older than the Rust sources: ./install.sh rebuilds it", True
    return line, False


def _older_than_sources(exe: str, built: float) -> bool:
    """A checkout's own build (target/…) that predates a change under crates/: turns would run yesterday's core."""
    root = Path(__file__).resolve().parent.parent
    try:
        Path(exe).resolve().relative_to(root / "target")
    except ValueError:
        return False                      # an installed aurora-rs: no sources to compare with
    try:
        return any(f.stat().st_mtime > built for f in (root / "crates").rglob("*.rs"))
    except OSError:
        return False


_RUST_ERROR_FOLLOWUPS = ("context is full —", "rate-limited by the provider —")
INSTALL_HINT = "aurora-rs not found: ./install.sh installs it, or set AURORA_RS to the binary"


class Core:
    """One `aurora-rs --core` process, for one model."""

    def __init__(self, exe: str, config_path: str, model: str, web: bool = False, bridge: bool = False, provider: str = ""):
        env = dict(os.environ, AURORA_EXT_QUIET="1", AURORA_EXT_BUNDLED=str(Path(__file__).resolve().parent / "extensions_bundled"), AURORA_PYTHON=os.environ.get("AURORA_PYTHON") or sys.executable,
                   PYTHONPATH=os.pathsep.join(p for p in (str(Path(__file__).resolve().parent.parent),
                                                          os.environ.get("PYTHONPATH", "")) if p))
        fd, self.recall_state = tempfile.mkstemp(prefix="aurora-recall-")      # R698: 0600; rewritten before each turn
        os.close(fd)
        self._drop_recall = weakref.finalize(self, Path(self.recall_state).unlink, missing_ok=True)
        env["AURORA_RECALL_STATE"] = self.recall_state
        self.key = (config_path, model, web, bridge, provider)
        # R500: the web page's core runs with the path guard on and commands boxed (unless sandbox: off)
        self.proc = subprocess.Popen([exe, "--core", *(["--web"] if web else []), *(["--provider-bridge"] if bridge else []), "--config", config_path, "--model", model,
                                      *(["--provider", provider] if provider else [])],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env,
                                     text=True, encoding="utf-8", errors="replace", bufsize=1)
        self.lines: queue.Queue = queue.Queue()
        threading.Thread(target=self._pump, daemon=True).start()
        first = self._next(timeout=60)
        if not first or first.get("ev") != "ready" or first.get("protocol") != PROTOCOL:
            self.close()
            raise RuntimeError(f"aurora-rs --core did not start ({first!r})")
        if not {"plan", "compact"} <= set(first.get("features") or []):       # R674: an older build would run writes in plan mode
            self.close()
            raise RuntimeError("aurora-rs is older than this Aurora (no plan mode or compaction): ./install.sh rebuilds it")
        self.tools = first.get("tools", [])

    def _pump(self):
        while line := self.proc.stdout.readline(_MAX_LINE + 1):
            if len(line) > _MAX_LINE:                   # R705: the rest of it is not read
                self.lines.put({"ev": "malformed"})
                return
            line = line.strip()
            if line:
                try:
                    msg = json.loads(line)
                except ValueError:
                    msg = None
                # R703: a lost line may be a question the core waits on or its `done`: never skipped
                self.lines.put(msg if isinstance(msg, dict) and msg.get("ev") else {"ev": "malformed"})
        self.lines.put(None)

    def _next(self, timeout=None):
        try:
            return self.lines.get(timeout=timeout)
        except queue.Empty:
            return {}

    def write(self, obj) -> None:
        self.proc.stdin.write(json.dumps(obj, ensure_ascii=False) + "\n")
        self.proc.stdin.flush()

    def answer(self, obj) -> None:
        """R636: a write mid-turn. A core that died says so by closing its output, which ends the turn."""
        try:
            self.write(obj)
        except (OSError, ValueError):
            pass

    def send_start(self, obj, cancelled) -> None:
        """R703: the turn's request, written off this thread: a core that stopped reading fills the pipe, and Esc
        must still end the turn. Raises what the write raised."""
        failed: list = []

        def run():
            try:
                self.write(obj)
            except (OSError, ValueError) as e:
                failed.append(e)
        t = threading.Thread(target=run, daemon=True)
        t.start()
        since = None
        while t.is_alive():
            t.join(_POLL_S)
            if since is None and cancelled():
                since = time.monotonic()
            if since is not None and time.monotonic() - since > _CANCEL_GRACE_S:
                self.kill()
                t.join(5)
                raise BrokenPipeError("the core did not read the turn")
        if failed:
            raise failed[0]

    def cancel(self) -> None:
        """R703: off this thread, for the same reason."""
        threading.Thread(target=self.answer, args=({"op": "cancel"},), daemon=True).start()

    def kill(self) -> None:
        """R703: a core that does not answer is not asked to leave."""
        self._drop_recall()
        self.proc.kill()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass

    def alive(self) -> bool:
        return self.proc.poll() is None

    def tell_recall(self, engine) -> None:
        """R698: the live chat and whether past chats may be read, for the extension host. On any doubt: refuse."""
        from . import recall
        try:
            state = recall.live_state(engine)
        except Exception:
            state = {}
        try:
            write_text_atomic(Path(self.recall_state), json.dumps(state))
        except OSError:
            # a stale "allowed" must not outlive a failed write
            Path(self.recall_state).unlink(missing_ok=True)

    def close(self) -> None:
        self._drop_recall()
        try:
            if self.alive():
                self.write({"op": "shutdown"})
                self.proc.stdin.close()
                self.proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired, ValueError):
            self.proc.kill()


def _core_for(engine, model: str) -> Core:
    from . import guard
    core = getattr(engine, "_rust_core", None)
    # R505: a provider object given in-process (embedding, tests) runs in Python, the loop in Rust
    bridge = "_provider_for" in vars(engine)
    exe = binary()
    try:                       # R526: a rebuilt aurora-rs (./install.sh) is picked up at the next turn, not at a restart
        stamp = os.stat(exe).st_mtime_ns
    except (OSError, TypeError):
        stamp = 0
    # R635: two providers may have a model of the same name (`local` on two machines): the core must use the picked one
    cur = getattr(engine, "current", None) or {}
    pkey = str(cur.get("provider") or "") if not bridge and cur.get("model") == model else ""
    key = (engine.config_path, model, guard.WEB, bridge, pkey)
    if core is None or core.key != key or not core.alive() or getattr(core, "exe", None) != (exe, stamp):
        if core is not None:
            core.close()
        core = Core(exe, engine.config_path, model, web=guard.WEB, bridge=bridge, provider=pkey)
        core.exe = (exe, stamp)
        engine._rust_core = core
    return core


def _answer_approve(cb, tool, args, diff, provider=None, model=""):
    """The gate's answer for the core. R605: "e" (explain, R103) is answered here, in Python, with the same
    side completion the Python loop uses, then the same challenge is asked again; the core only ever sees
    the final answer, so aurora-core/1 needs no new message."""
    while True:
        a = cb.approve(tool, args, diff)
        key = a[0] if isinstance(a, tuple) else a
        if key != "e":
            return list(a) if isinstance(a, tuple) else a
        if provider is None:
            cb.notify("explanations are not available here")
            continue
        state, why = cb.budget() if cb.budget else ("ok", "")       # R712: paid for, so under the limit too
        if state == "stop":
            cb.notify(why)
            continue
        cb.notify(agent._explain_tool_call(provider, model, tool, args, cancel=cb.cancelled, spend=cb.spend))


def _tokens(msg) -> tuple[int, int, int]:
    return msg.get("input_tokens") or 0, msg.get("output_tokens") or 0, msg.get("cached_input_tokens") or 0


def _system_text(system) -> str:
    if isinstance(system, list):        # cache-block form: the text of each block
        return "\n\n".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in system)
    return system or ""


def _bridged_request(engine, core, provider, msg, cb, contain=False) -> dict:
    """R505: run one model request on the Python provider object, streaming its text to the core."""
    from .providers.base import MalformedToolCall, ProviderError

    def on_text(chunk):
        core.answer({"op": "provider_chunk", "kind": "text", "chunk": chunk})
    if cb.cancelled():
        return {"result": {"stop_reason": "cancelled"}}
    try:
        r = provider.turn(msg.get("model", ""), msg.get("messages") or [], msg.get("system", ""), msg.get("tools") or None,
                          on_text, cb.cancelled)
    except MalformedToolCall as e:
        return {"error": str(e), "malformed": True}
    except ProviderError as e:
        return {"error": str(e), "malformed": False}
    except BaseException as e:
        if contain and isinstance(e, Exception):
            return {"error": f"{type(e).__name__}: {e}", "malformed": False}     # R706: no summary, as any failed request
        core.close()                                # the core waits on this answer: end it, then let it escape
        engine._rust_core = None
        raise
    return {"result": {"text": r.text or "", "stop_reason": r.stop_reason or "",
                       "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments} for c in r.tool_calls],
                       "input_tokens": r.input_tokens or 0, "output_tokens": r.output_tokens or 0,
                       "cached_input_tokens": getattr(r, "cached_input_tokens", 0) or 0,
                       "reasoning_tokens": getattr(r, "reasoning_tokens", 0) or 0,
                       "reasoning_chars": getattr(r, "reasoning_chars", 0) or 0},
            "assistant_message": provider.assistant_message(r)}


_SCAN_TIMEOUT_S = 60.0
_scan_lock = threading.Lock()
_scanner: tuple | None = None      # (key, process)


def _scan_answer(line: str, n: int) -> list:
    """R711: the scanner's line for a text of `n` characters; ValueError for anything but [[kind, start, end], …] inside
    it, in order: an answer nobody can read is not "no secrets"."""
    got = json.loads(line) if line.endswith("\n") else None
    if not isinstance(got, list):
        raise ValueError("not a list")
    out, pos = [], 0
    for m in got:
        kind, s, e = m
        if not (isinstance(kind, str) and type(s) is int and type(e) is int and pos <= s < e <= n):
            raise ValueError("not a match")
        out.append((kind, s, e))
        pos = e
    return out


def scan_secrets(text: str) -> list:
    """TurnCore.scan_secrets: one `aurora-rs --secrets-scan` per process, any thread."""
    global _scanner
    exe = binary()
    if exe is None:
        raise CoreUnavailable(INSTALL_HINT)
    # a lone surrogate is not JSON text for the core; same length, so the positions still hold
    line = json.dumps(re.sub("[\ud800-\udfff]", "\ufffd", text)) + "\n"
    with _scan_lock:
        try:
            key = (exe, os.stat(exe).st_mtime_ns, os.getpid())
            if _scanner is None or _scanner[0] != key or _scanner[1].poll() is not None:
                if _scanner is not None and _scanner[0][2] == os.getpid():
                    _scanner[1].kill()
                    _scanner[1].wait()
                _scanner = (key, subprocess.Popen([exe, "--secrets-scan"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                  stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                                                  start_new_session=True))
            proc = _scanner[1]
            timer = threading.Timer(_SCAN_TIMEOUT_S, proc.kill)
            timer.daemon = True
            timer.start()
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
                return _scan_answer(proc.stdout.readline(), len(text))
            finally:
                timer.cancel()
        except BaseException as e:
            # R711: also after Ctrl+C: the answer still in the pipe would be taken for the next text's
            if _scanner is not None and _scanner[0][2] == os.getpid():
                _scanner[1].kill()
                _scanner[1].wait()
            _scanner = None
            if not isinstance(e, (OSError, ValueError, TypeError)):
                raise
            raise CoreUnavailable(f"the secret scanner of {exe} did not answer: an older aurora-rs? ({INSTALL_HINT})") from e


def run_turn(engine, provider, model: str, cb, tools_enabled: bool) -> agent.Turn:
    """Grow `engine.messages`, drive `cb`, return a Turn."""
    if not getattr(engine, "config_path", None):
        raise CoreUnavailable("no config file: the Rust core needs one")
    if binary() is None:
        raise CoreUnavailable(INSTALL_HINT)
    try:
        core = _core_for(engine, model)
    except (OSError, RuntimeError) as e:
        raise CoreUnavailable(f"{e.__class__.__name__}: {e}") from e
    try:
        return _run_on(core, engine, provider, model, cb, tools_enabled)
    except CoreUnavailable:
        raise
    except BaseException:       # R636: the turn escaped (a front end or the session log raised): its core must not run on
        core.close()
        if getattr(engine, "_rust_core", None) is core:
            engine._rust_core = None
        raise


def compact(engine, provider, model: str, limit: int, keep_recent_tokens: int, require_summary: bool, notify, cancel) -> dict:
    """R706: TurnCore.compact, with the turn's rules for a core that hangs or dies (R703)."""
    if not getattr(engine, "config_path", None):
        raise CoreUnavailable("no config file: the Rust core needs one")
    if binary() is None:
        raise CoreUnavailable(INSTALL_HINT)
    cancelled = cancel or (lambda: False)
    cb = agent.AgentCallbacks(on_text=lambda t: None, on_tool_start=lambda *a: None, on_tool_result=lambda *a: None,
                              approve=lambda *a: "s", ask_continue=lambda n: False,
                              notify=notify or (lambda t: None), cancelled=cancelled)
    try:
        core = _core_for(engine, model)
        core.send_start({"op": "compact", "messages": list(engine.messages), "system": _system_text(engine.system),
                         "keep_recent_tokens": keep_recent_tokens, "require_summary": require_summary,
                         "context_limit": limit, "used": int(getattr(engine, "_used", 0) or 0)}, cancelled)
    except (OSError, RuntimeError, ValueError) as e:
        engine._rust_core = None
        raise CoreUnavailable(f"{e.__class__.__name__}: {e}") from e
    asked, heard = False, time.monotonic()
    try:
        while True:
            msg = core._next(timeout=_POLL_S)
            if msg == {}:
                if not asked and cancelled():
                    core.cancel()
                    asked, heard = True, time.monotonic()
                elif asked and time.monotonic() - heard > _CANCEL_GRACE_S:
                    raise CoreUnavailable("the core did not stop when cancelled")
                continue
            ev = (msg or {}).get("ev")
            if ev == "provider":
                value = _bridged_request(engine, core, provider, msg, cb, contain=True)
                if not asked and cancelled():     # Stop that lands with the summary: the core must hear it BEFORE the
                    core.cancel()                 # answer, or it folds a summary the user stopped (and logs it)
                    asked = True
                core.answer({"op": "answer", "id": msg["id"], "value": value})
            elif ev == "log":
                engine.session.log(msg.get("event"), **(msg.get("data") or {}))
            elif ev == "event":
                if msg.get("type") == "notice":
                    cb.notify(msg.get("message", ""))
                elif msg.get("type") == "spend" and hasattr(engine, "add_spend"):       # R712
                    engine.add_spend(provider, model, *_tokens(msg))
            elif ev == "compacted":
                if msg.get("folded"):
                    engine.messages[:] = msg.get("messages") or []
                return {k: msg.get(k) for k in ("folded", "summarized", "failure", "used")}
            else:
                raise CoreUnavailable("the core stopped during the compaction")
            heard = time.monotonic()
    except BaseException:
        core.kill()
        engine._rust_core = None
        raise


def _run_on(core, engine, provider, model: str, cb, tools_enabled: bool) -> agent.Turn:
    sent = list(engine.messages)
    prompt = next((m.get("content", "") for m in reversed(sent) if m.get("role") == "user"), "")
    start = ({
        "op": "turn", "messages": sent, "prompt": prompt if isinstance(prompt, str) else "",
        # R506: the system prompt Python composed (notes, skills, …): the model sees the same one on both cores
        "system": _system_text(engine.system),
        "tools": bool(tools_enabled),
        "steer": cb.steer is not None,                  # R639: this adapter answers `steer`
        "plan": cb.plan_mode is not None,               # R674: and `plan`, before every gated call
        "session_rules": approve.session_rules(),
        **({"secret_allowlist": sorted(cb.secret_allowlist)} if cb.secret_allowlist is not None else {}),
        **({"secret_session_keep": sorted(cb.secret_session_keep)} if cb.secret_session_keep is not None else {}),
        "auto_approve": bool(cb.auto_approve and cb.auto_approve()),
        "max_iterations": engine.max_iterations,
        "compaction": {"auto": bool(getattr(engine, "auto_compact", True)),
                       "threshold_pct": float(getattr(engine, "auto_compact_threshold_pct", 80)),
                       "keep_recent_tokens": int(getattr(engine, "compact_keep_recent_tokens", 20000)),
                       "context_limit": int(engine.context_stats().limit or 0),
                       "used": int(getattr(engine, "_used", 0) or 0),
                       "count": int(getattr(engine, "compactions", 0) or 0)},
    })
    core.tell_recall(engine)
    try:
        core.send_start(start, cb.cancelled)
    except (OSError, ValueError) as e:
        core.close()
        engine._rust_core = None
        raise CoreUnavailable(f"{e.__class__.__name__}: {e}") from e
    turn = agent.Turn()
    turn_start = time.time()
    rendered_error = False
    cancel_sent = False
    heard = time.monotonic()                        # R703: the last message, or the cancel
    if cb.cancelled():                              # Python's loop checks before every request: so does this one
        core.cancel()
        cancel_sent = True
    on_think = getattr(provider, "on_think", None)
    had = False
    while True:
        if had:
            heard = time.monotonic()
        msg = core._next(timeout=_POLL_S)
        had = msg != {}
        if msg == {}:
            if not cancel_sent and cb.cancelled():
                core.cancel()
                cancel_sent = True
                heard = time.monotonic()
            elif cancel_sent and time.monotonic() - heard > _CANCEL_GRACE_S:
                cb.notify("the Rust core did not stop when cancelled — it was killed; the next turn starts a new core")
                core.kill()
                engine._rust_core = None
                turn.cancelled = True
                return turn
            continue
        if msg is None:
            cb.notify("the Rust core stopped mid-turn — this turn ended; the next one starts a new core")
            engine._rust_core = None
            turn.cancelled = True
            return turn
        ev = msg.get("ev")
        # R713: an unknown message, or a question without its number, may be one the core waits on: never skipped
        if not isinstance(ev, str) or ev not in _KNOWN or (ev in _ASKS and type(msg.get("id")) is not int):
            ev = "malformed"
        if ev == "malformed":                       # R703
            cb.notify("the Rust core sent a message that cannot be read — this turn ended; the next one starts a new core")
            core.kill()
            engine._rust_core = None
            turn.cancelled = True
            return turn
        if ev == "error" and str(msg.get("message", "")).startswith("unknown request") and not turn.produced:
            core.close()                # R636: the core did not understand the turn: it would be waited for without end
            engine._rust_core = None
            raise CoreUnavailable(f"the core refused the turn ({str(msg.get('message'))[:200]})")
        if ev == "event":
            kind = msg.get("type")
            if kind == "text":
                cb.on_text(msg.get("chunk", ""))
                turn.produced = True
            elif kind == "think":
                if on_think:
                    on_think(msg.get("chunk", ""))
            elif kind == "tool_start":
                cb.on_tool_start(msg.get("name"), msg.get("args") or {})
            elif kind == "tool_result":
                cb.call_args = msg.get("args") or {}
                cb.on_tool_result(msg.get("name"), msg.get("output", ""))
                turn.produced = True
            elif kind == "usage":
                if cb.on_usage is not None:
                    cb.on_usage(msg.get("input_tokens", 0), msg.get("output_tokens", 0),
                                msg.get("cached_input_tokens", 0))
            elif kind == "spend":                                       # R712: a fold's summary request
                if cb.spend is not None:
                    cb.spend(*_tokens(msg))
            elif kind == "notice":
                text = msg.get("message", "")
                if text.startswith("provider error: "):      # R504: Python's wording, never the raw config-key name
                    rendered_error = True
                    for line in agent.provider_error_notices(provider, text[len("provider error: "):]):
                        cb.notify(line)
                elif rendered_error and text.startswith(_RUST_ERROR_FOLLOWUPS):
                    pass                                        # already said by provider_error_notices
                else:
                    cb.notify(text)
        elif ev == "log":
            # tool records are written by cb.on_tool_result, as on the Python loop
            data = msg.get("data") or {}
            if msg.get("event") == "approval" and cb.on_approval is not None:     # the engine's own writes this record
                try:                    # R133c: a logging callback never kills the turn
                    cb.on_approval(data.get("tool", ""), data.get("decision", ""), data.get("detail", ""))
                except Exception:
                    pass
            elif msg.get("event") != "tool":
                engine.session.log(msg.get("event"), **data)
        elif ev == "provider":
            core.answer({"op": "answer", "id": msg["id"], "value": _bridged_request(engine, core, provider, msg, cb)})
        elif ev == "approve":
            core.answer({"op": "answer", "id": msg["id"],
                        "value": _answer_approve(cb, msg.get("tool"), msg.get("args") or {}, msg.get("diff", ""),
                                                 provider, model)})
        elif ev == "continue":
            n = msg.get("iterations", 0)
            if (cb.auto_continue and cb.auto_continue() and n < agent.AUTO_CONTINUE_MAX_ROUNDS
                    and time.time() - turn_start < agent.AUTO_CONTINUE_MAX_SECS):
                value = True        # R314: one more block without asking, up to the backstops; then the prompt returns
            else:
                a = cb.ask_continue(msg.get("iterations", 0))
                value = list(a) if isinstance(a, tuple) else bool(a)
            core.answer({"op": "answer", "id": msg["id"], "value": value})
        elif ev == "plan":                          # R674: asked live, so switching it on mid-turn holds
            core.answer({"op": "answer", "id": msg["id"], "value": bool(cb.plan_mode and cb.plan_mode())})
        elif ev == "budget":                        # the spend limit, checked by the front end that keeps the costs
            state = cb.budget() if cb.budget else ("ok", "")
            core.answer({"op": "answer", "id": msg["id"], "value": list(state)})
        elif ev == "steer":                         # R639: lines typed mid-turn, for the round's last tool result
            typed = [] if cb.cancelled() else [n for n in (cb.steer() if cb.steer else []) if n]
            if typed:
                cb.notify(f"steer delivered ({len(typed)} line{'s' if len(typed) != 1 else ''} typed mid-turn)")
            core.answer({"op": "answer", "id": msg["id"], "value": typed})
        elif ev == "secret":
            sc = cb.secret_challenge
            value = sc(msg.get("context", ""), [], source_text=msg.get("summary", "")) if sc else "stop"
            core.answer({"op": "answer", "id": msg["id"], "value": value})
        elif ev == "done":
            out, t = msg.get("messages") or [], msg.get("turn") or {}
            if len(out) >= len(sent) and out[:len(sent)] == sent:
                engine.messages.extend(out[len(sent):])
            else:                                   # folded mid-turn: history was rewritten
                engine.messages[:] = out
            for k in ("input_tokens", "output_tokens", "billed_input", "cached_input", "reasoning_tokens",
                      "reasoning_chars", "last_request_latency", "iterations", "degraded", "cancelled",
                      "gen_tokens", "gen_secs"):
                if k in t:
                    setattr(turn, k, t[k])
            turn.last_output_tokens = int(t.get("last_output_tokens") or 0)
            for tool, rules in (t.get("session_rules") or {}).items():       # R334: "t" answers given on the core
                for rule in rules:
                    if rule not in approve._SESSION_RULES.setdefault(tool, []):
                        approve._SESSION_RULES[tool].append(rule)
            for k in ("secret_allowlist", "secret_session_keep"):    # what this turn added, back to the front end's sets
                mine = getattr(cb, k)
                if mine is not None and isinstance(t.get(k), list):
                    mine.update(t[k])
            if isinstance(t.get("compactions"), int):
                engine.compactions = t["compactions"]
            turn.produced = turn.produced or len(engine.messages) > len(sent)
            if t.get("auto_approve") and cb.set_auto_approve and not (cb.auto_approve and cb.auto_approve()):
                cb.set_auto_approve(True)               # R348: "o" at a gate
            if t.get("error"):
                turn.events.append({"error": t["error"]})
            return turn
