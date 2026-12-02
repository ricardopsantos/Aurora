"""Full-screen terminal UI — chat pane that scrolls, prompt pinned at the
bottom (requirement: scrolling the conversation must never move the input).

Layout (prompt_toolkit Application, alternate screen):

    ┌───────────────────────────────────────┐
    │ chat pane (scrollable)                  │
    ├───────────────────────────────────────┤  ← dim rule
    │ > input (Ctrl+J newline)                │
    │ model │ ctx │ cost │ session          │
    │ / commands · ! bash · ? Help · Esc…   │
    └───────────────────────────────────────┘

Reuse strategy: all existing flows (slash commands, /model picker, approvals,
bootstrap prompts) are plain print()/input() code in ui.py. A single worker
"session thread" runs them with sys.stdout redirected into the chat pane and
builtins.input() routed to the pinned input field ("question mode"), so the
whole REPL feature set works unchanged inside the full-screen app. The UI
event loop itself never prints.
"""

import builtins
import io
import os
import queue
import re
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

from prompt_toolkit.application import Application, get_app
from prompt_toolkit.completion import Completer, PathCompleter
from prompt_toolkit.data_structures import Point
from prompt_toolkit.document import Document
from prompt_toolkit.filters import Condition, to_filter
from prompt_toolkit.input.ansi_escape_sequences import ANSI_SEQUENCES
from prompt_toolkit.formatted_text import ANSI
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import (
    Dimension,
    Float,
    FloatContainer,
    HSplit,
    Layout,
    ScrollablePane,
    Window,
)
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.layout.menus import CompletionsMenu, CompletionsMenuControl
from prompt_toolkit.mouse_events import MouseButton, MouseEventType
from prompt_toolkit.styles import Style
from prompt_toolkit.widgets import TextArea

from . import bashmode, bootstrap, colors, rewind, tools, ui
from .colors import BOLD, CYAN, GREEN, RED, RESET, URL_RE, YELLOW, dim
from .colors import strip_dangerous_escapes as _strip_dangerous_escapes
from .engine import Engine
from .paths import aurora_home, write_text_preserving


def _fmt_secs(secs: int) -> str:
    """R313: whole seconds under a minute ("42s"), m:ss from 60s on
    ("11:49") — "709s" is unreadable at a glance on long local-model runs."""
    secs = int(secs)
    return f"{secs}s" if secs < 60 else f"{secs // 60}:{secs % 60:02d}"


def _low_chatter_output():
    """prompt_toolkit's `mouse_support=True` always requests mode 1003
    ("any-event" tracking, `output.enable_mouse_support` in
    `prompt_toolkit/output/vt100.py`) — a report on EVERY mouse pixel of
    movement, held button or not. Aurora only ever needs motion while a
    button is down (drag-to-select in `_ChatControl.mouse_handler`); the
    rest is pure chatter.

    Reported bug: over an SSH session (Mac → the server), moving/dragging the mouse
    over the terminal sometimes typed garbage like `90;13M5;77;18M...` into
    the prompt. That's an unconsumed mouse-tracking escape sequence
    (`\\x1b[<0;90;13M`-shaped) falling through to plain self-insert — it
    happens when the volume of 1003 events outpaces whatever the terminal
    emulator/pty is able to keep synchronized, and a fragment lands
    mid-sequence. Mode 1002 ("button-event" tracking: motion only while a
    button is held) reports nothing while the mouse just sits there or
    moves without a click, cutting the event volume drastically for the
    exact case that was overwhelming it, with no loss of the drag-select
    feature since that already gates on `MouseButton.LEFT` being held.

    Returns a real `Output` with just `enable_mouse_support`/
    `disable_mouse_support` patched to send 1002 instead of 1003 — `None`
    when this isn't a patchable Vt100 output (e.g. Windows), so the caller
    falls back to `Application`'s own default via `output=None`."""
    from prompt_toolkit.output.defaults import create_output
    from prompt_toolkit.output.vt100 import Vt100_Output
    output = create_output()
    if not isinstance(output, Vt100_Output):
        return None

    def enable_mouse_support(self=output) -> None:
        self.write_raw("\x1b[?1000h")
        self.write_raw("\x1b[?1002h")   # drag-only, not 1003's any-motion
        self.write_raw("\x1b[?1015h")
        self.write_raw("\x1b[?1006h")

    def disable_mouse_support(self=output) -> None:
        self.write_raw("\x1b[?1000l")
        self.write_raw("\x1b[?1015l")
        self.write_raw("\x1b[?1006l")
        self.write_raw("\x1b[?1002l")

    output.enable_mouse_support = enable_mouse_support
    output.disable_mouse_support = disable_mouse_support
    return output


_DOUBLE_CLICK_S = 0.3     # same window prompt_toolkit's BufferControl uses
# R349: lines that cancel the running turn when typed mid-turn.
_STOP_WORDS = frozenset({"stop", "/stop"})

# R252: how often a blocking ask re-checks for a confirmed cancel. Same
# cadence `providers.base.cancellable_sse` polls at, for the same reason —
# short enough that Esc feels immediate, long enough not to spin.
_CANCEL_POLL_S = 0.15
_SCROLL_STEP = 3          # wheel ticks are per-notch; keep it gentle
_PAGE_STEP = 10


# R348: Ctrl+Enter has no key of its own in prompt_toolkit. Terminals that
# report it send CSI-u (kitty protocol) or xterm's modified-key form; both are
# mapped onto one otherwise-unused key so it can be bound.
_CTRL_ENTER_KEY = Keys.F24
for _seq in ("\x1b[13;5u", "\x1b[27;5;13~"):
    ANSI_SEQUENCES[_seq] = _CTRL_ENTER_KEY


class InputLineBusy(Exception):
    """R253: raised instead of blocking when a thread that must not wait for
    the single-slot input line (the side worker) asks for it while another
    thread holds it. Caught where the side channel dispatches, and reported
    as a refusal with a reason — never silently swallowed, which would look
    identical to the command having run and printed nothing."""

# R102: tools whose status-bar phase word gets replaced by a short "what's
# actually running" label — the ones that can run long enough, and opaquely
# enough, that "thinking… Ns" is actively misleading while they execute.
# Deliberately NOT every tool: a read/grep/edit is near-instant, and naming
# every tool call here would be status-bar churn, not a useful signal.
_RUNNING_COMMAND_TOOLS = {"run_command": "running", "wait_until": "waiting on"}
_RUNNING_NOTE_MAX = 60

# R110: /nano — a small built-in text editor, not a shell-out to real nano
# (bash mode has no PTY — see R107's docstring — so an actual interactive
# terminal program can't run through it). Extension allowlist + size cap
# keep it to "plain text files", the only thing it's meant to handle.
_NANO_EXTS = (".txt", ".md", ".json", ".yml", ".yaml", ".xml", ".sh")
_NANO_MAX_BYTES = 1_000_000
_NANO_WHEEL_LINES = 3   # document lines per mouse-wheel notch
# filenames inside bash-mode command output (e.g. `ls`) get linkified the
# same way bare URLs already are (see _linkify_fragments) — backtracking
# naturally excludes trailing punctuation (a comma, closing paren, ...)
# without needing an explicit boundary: greedy \S+ only holds onto exactly
# what's needed for the extension alternation to match. The trailing
# `(?!\S)` is NOT optional, though: without it "notes.txtbak" or
# "archive.txt.bak" would match just the "notes.txt"/"archive.txt" PREFIX
# (nothing after the alternation forces the rest to be consumed) — a
# wrong/nonexistent filename that either fails to open or, worse, silently
# opens some unrelated file that happens to share that prefix.
_NANO_FILENAME_RE = re.compile(
    r"\S+\.(?:" + "|".join(e[1:] for e in _NANO_EXTS) + r")(?!\S)",
    re.IGNORECASE)


class _SafeCompletionsMenuControl(CompletionsMenuControl):
    """prompt_toolkit's completion-menu mouse handler asserts an active
    `complete_state` on MOUSE_UP, but a stray click on the (now stale) menu
    region after completions cleared — e.g. clicking after returning to the
    terminal window — arrives with `complete_state is None` and the assert
    crashes the whole app. Ignore mouse events when no completion is active."""
    def mouse_handler(self, mouse_event):
        if get_app().current_buffer.complete_state is None:
            return None
        return super().mouse_handler(mouse_event)

    def create_content(self, width, height):
        """R332: pad every row to the full width. The control paints only the
        cells it has text for, so the transcript (or the rule above the
        prompt) showed through to the right of short rows."""
        from prompt_toolkit.utils import get_cwidth
        content = super().create_content(width, height)
        inner = content.get_line

        def get_line(i):
            frags = list(inner(i))
            used = sum(get_cwidth(f[1]) for f in frags)
            if used < width:
                style = frags[-1][0] if frags else "class:completion-menu"
                frags.append((style, " " * (width - used)))
            return frags
        content.get_line = get_line
        return content


def _ellipsize_middle(text: str, width: int) -> str:
    """R331: `/tmp/…/ux/work` — keep the head and the tail of a long path."""
    if width < 8 or len(text) <= width:
        return text
    keep = width - 1
    head = keep // 3
    return text[:head] + "…" + text[len(text) - (keep - head):]


def _clip_frags(frags: list, width: int) -> list:
    """R331: cut each row of a formatted-text status bar at `width` columns with
    a trailing `…`, instead of letting the terminal wrap or chop it mid-word.
    Click handlers (3rd tuple item) are kept on the fragments that survive."""
    out, col = [], 0
    dropping = False
    for frag in frags:
        style, text = frag[0], frag[1]
        rest = frag[2:]
        pieces = text.split("\n")
        for i, piece in enumerate(pieces):
            if i:
                out.append(("", "\n"))
                col, dropping = 0, False
            if dropping or not piece:
                continue
            room = width - col
            if len(piece) <= room:
                out.append((style, piece, *rest))
                col += len(piece)
            elif style.endswith("hint"):
                # a hint row loses WHOLE hints from the right, never half of one
                while out and out[-1][1].strip() in ("·", ""):
                    col -= len(out.pop()[1])
                if col + 2 <= width:
                    out.append((style, " …"))
                col, dropping = width, True
            else:
                out.append((style, piece[:max(room - 1, 0)] + "…", *rest))
                col, dropping = width, True
    return out


class _AboveInputFloat(Float):
    """R455 (#31): the completion menu sits directly above the input box. Placed
    at the cursor it drew over the input's lower border and the status bar
    whenever it was short enough to fit below. `bottom` is read on every
    render, so a multi-line draft moves the menu up with it."""

    def __init__(self, tui, **kw):
        super().__init__(**kw)
        self._tui = tui

    @property
    def bottom(self):
        t = self._tui
        try:
            info = t.input.window.render_info
            rows = info.window_height if info else 1
        except Exception:
            rows = 1
        top_rule = 1 if (t._question is None and t._menu_options is None) else 0
        return rows + top_rule + 1 + 3       # input, its two rules, status bar

    @bottom.setter
    def bottom(self, _value):
        pass                                  # Float.__init__ assigns it


def _completions_menu() -> CompletionsMenu:
    """A CompletionsMenu whose control is crash-guarded (see above)."""
    menu = CompletionsMenu(max_height=10, scroll_offset=1)
    menu.content.content = _SafeCompletionsMenuControl()
    menu.content.dont_extend_width = to_filter(False)   # R332: fill the row
    return menu


class _ChatControl(FormattedTextControl):
    """Chat text control that consumes wheel events itself — the default
    Window scroll would fight the follow-the-tail cursor anchor. Everything
    else (e.g. clicks on a collapsed-thinking header fragment) goes to the
    normal per-fragment dispatch."""

    def __init__(self, tui, **kw):
        self._tui = tui
        super().__init__(**kw)

    def create_content(self, width, height):
        """R289: lines come from the Tui's incrementally-maintained cache and
        are materialised only when the Window asks for them — i.e. the
        visible rows (plus the few the wrap/scroll logic probes). The stock
        implementation split the whole transcript into lines and hashed
        every fragment on every call, which made frame time linear in
        scrollback (63ms at 9.6k lines)."""
        from prompt_toolkit.layout.controls import UIContent
        tui = self._tui
        lines = tui._render_lines()
        pad = tui._pad()
        sel = tui._sel or tui._sel_frozen
        n = len(lines)

        def get_line(i: int):
            if i < pad:
                return []
            y = i - pad
            if y >= n:
                return []
            frags = lines[y]
            if sel is not None:
                (y0, x0), (y1, x1) = sel
                if y0 <= y <= y1:
                    start = (0, x0) if y == y0 else (0, 0)
                    end = (0, x1) if y == y1 else (1, 0)
                    frags = _overlay(frags, start, end)
            return [(f[0], f[1]) for f in frags]

        return UIContent(get_line=get_line, line_count=pad + max(n, 1),
                         show_cursor=self.show_cursor,
                         cursor_position=(self.get_cursor_position()
                                          if self.get_cursor_position else None))

    def _dispatch_click(self, mouse_event):
        """R289: the per-fragment handler dispatch FormattedTextControl did
        from its last full fragment list, done from the line cache."""
        tui = self._tui
        y = mouse_event.position.y - tui._pad()
        lines = tui._lines
        if not 0 <= y < len(lines):
            return NotImplemented
        count = 0
        for item in lines[y]:
            count += len(item[1])
            if count > mouse_event.position.x:
                return item[2](mouse_event) if len(item) >= 3 else NotImplemented
        return NotImplemented

    def mouse_handler(self, mouse_event):
        ev = mouse_event.event_type
        if ev == MouseEventType.SCROLL_UP:
            self._tui.scroll_by(-_SCROLL_STEP)
            return None
        if ev == MouseEventType.SCROLL_DOWN:
            self._tui.scroll_by(_SCROLL_STEP)
            return None
        # drag-select → auto-copy (R48). position is in content coords
        # (unwrapped line, column) — the Window undoes wrapping for us.
        pos = (mouse_event.position.y, mouse_event.position.x)
        if (ev == MouseEventType.MOUSE_DOWN
                and mouse_event.button == MouseButton.LEFT):
            self._tui.sel_begin(pos)
            return None
        if (ev == MouseEventType.MOUSE_MOVE
                and mouse_event.button == MouseButton.LEFT):
            return self._tui.sel_drag(pos)
        if ev == MouseEventType.MOUSE_UP:
            if self._tui.sel_finish():
                return None          # a drag ended in a copy — swallow it
            # SGR terminals report LEFT on release, legacy (X10/urxvt) ones no button; only a right/middle release is ignored
            if (mouse_event.button in (MouseButton.LEFT, MouseButton.NONE)
                    and self._tui.chat_double_click(pos)):
                return None          # a word was selected + copied — swallow it
            # plain click → per-fragment handlers (thinking toggle)
            return self._dispatch_click(mouse_event)
        return self._dispatch_click(mouse_event)


def _span(text, y, x):
    """(line, col) reached after `text`, from (y, x)."""
    nl = text.count("\n")
    if nl:
        return y + nl, len(text) - text.rfind("\n") - 1
    return y, x + len(text)


def _overlay(frags, start, end):
    """Re-style the (start..end) content range (tuple-compared (line, col)
    positions) in reverse video. Splits only the fragments the selection
    crosses; everything fully outside passes through untouched.

    R96c: "passes through untouched" is now a list SLICE rather than an
    append per fragment. This runs on every frame while a selection is live
    or frozen — and a drag invalidates on every mouse-move — so the old
    per-fragment Python loop over the whole transcript cost 21ms/frame at
    102k fragments and got worse as the session grew. A fragment's position
    is only knowable from everything before it, so the walk to find the
    first crossing fragment is still linear; but walking is just a
    `count("\\n")` each, and it no longer builds a list as it goes.
    """
    n = len(frags)
    y, x = 0, 0
    i = 0
    while i < n:                       # walk to the first crossed fragment
        ey, ex = _span(frags[i][1], y, x)
        if (ey, ex) > start:
            break
        y, x = ey, ex
        i += 1
    if i == n:
        return list(frags)             # selection is past the content

    mid = []
    j = i
    while j < n and (y, x) < end:      # rebuild only what the range crosses
        f = frags[j]
        style, text = f[0], f[1]
        segs, cur, cin = [], [], False
        for ch in text:
            ins = start <= (y, x) < end
            if cur and ins != cin:
                segs.append((cin, "".join(cur)))
                cur = []
            cin = ins
            cur.append(ch)
            y, x = (y + 1, 0) if ch == "\n" else (y, x + 1)
        if cur:
            segs.append((cin, "".join(cur)))
        mid += [((style + " reverse") if inside else style, s, *f[2:])
                for inside, s in segs]
        j += 1
    return frags[:i] + mid + frags[j:]


def _open_url(url: str) -> None:
    import shutil
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    if shutil.which(opener):
        subprocess.Popen([opener, url],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        import webbrowser
        webbrowser.open(url)


def _url_click_handler(url: str):
    def handler(mouse_event):
        if mouse_event.event_type == MouseEventType.MOUSE_UP:
            _open_url(url)
            return None
        return NotImplemented
    return handler


def _merge_char_runs(frags):
    """`ANSI(text).__pt_formatted_text__()` emits ONE fragment PER
    CHARACTER (confirmed against the installed prompt_toolkit — it does
    not coalesce even same-style, escape-free runs). A substring regex
    (URL_RE, _NANO_FILENAME_RE) can never match a multi-character span
    against single-character fragments, so every downstream linkify pass
    needs same-style neighbors merged back into runs first — this was a
    silent no-op for URL-click before R110 surfaced it while wiring up
    filename-click (bash-mode output only).

    R148: accumulate each run in a list and `"".join` it once, instead of
    rebuilding `out[-1]`'s string per character. Since ANSI emits one
    fragment per character, the old `out[-1] = (f[0], out[-1][1] + f[1])`
    was a fresh string AND a fresh tuple per character — quadratic in run
    length, and CPython's in-place `+=` fast path doesn't apply because the
    target is a tuple slot, not a local. Measured on the real 4096-char
    `_MERGE_LIMIT` tail: 1.09ms → 0.49ms (2.2x); at 16k chars 6.18ms →
    1.90ms (3.3x), the gap widening exactly as a quadratic would. This runs
    on the tail entry on every frame while streaming."""
    out: list = []
    run: list[str] = []          # pending text for out[-1], not yet joined

    def _flush():
        if run:
            out[-1] = (out[-1][0], out[-1][1] + "".join(run))
            run.clear()

    for f in frags:
        if (out and not run and out[-1][0] == f[0]
                and len(out[-1]) == 2 and len(f) == 2):
            run.append(f[1])                     # start a run
        elif run and out[-1][0] == f[0] and len(f) == 2:
            run.append(f[1])                     # extend it
        else:
            _flush()
            out.append(f)
    _flush()
    return out


def _linkify_fragments(frags):
    """Split any bare URL out of each fragment's text and re-style it
    cyan+underline with a click handler that opens it (R3-style clickable
    links, chat pane only — see colors.linkify for the classic REPL's OSC-8
    equivalent, which this deliberately does NOT use; see colors.IN_TUI).
    Callers must pass already-merged fragments (see _merge_char_runs)."""
    out = []
    for f in frags:
        style, text = f[0], f[1]
        pos = 0
        matched = False
        for m in URL_RE.finditer(text):
            matched = True
            if m.start() > pos:
                out.append((style, text[pos:m.start()], *f[2:]))
            out.append(("class:link", m.group(0), _url_click_handler(m.group(0))))
            pos = m.end()
        if not matched:
            out.append(f)
        elif pos < len(text):
            out.append((style, text[pos:], *f[2:]))
    return out





class _ChatWriter(io.TextIOBase):
    """A file-like stdout: every write lands in the chat pane. The worker
    thread is the only printer; prompt_toolkit renders through its own
    Output object, so the redirect never touches the UI's escape codes.

    R170k: `write()` buffers until a newline instead of calling
    `self._tui.append()` (lock + `app.invalidate()`) on every single call.
    `print()` itself is the common case this actually helps: it calls
    `.write()` TWICE per statement — once for the joined args, once more
    for `end` (`"\n"` by default) — so `print("hello")` used to be two full
    append() round trips for one visible line. A blob with embedded
    newlines (a multi-line string, a subprocess's captured output) still
    flushes as soon as it's written, same as before — only the split
    between a print()'s content and its trailing newline is now one round
    trip instead of two. `flush()` was a no-op before this and nothing in
    Aurora's own code relied on it doing anything; it now actually pushes
    the buffered remainder, so `print(x, end="")` output — none exists in
    Aurora's own code today, but a user's own extension could reasonably
    write that way for a progress indicator — still reaches the screen the
    moment the writer explicitly asks for it, same contract a real
    terminal gives a partially-buffered stream.

    R171: subclasses `io.TextIOBase` so `isinstance(sys.stdout, io.IOBase)`
    holds for any extension that checks it, and so `write()`'s return value
    (chars ACCEPTED, not chars already flushed to screen) matches the
    standard buffered-stream contract instead of being an undocumented
    surprise — a real `io.BufferedWriter.write()` returns the same way while
    buffering internally."""

    def __init__(self, tui):
        self._tui = tui
        # R279: one buffer PER THREAD. Since R245/R253 the side worker prints
        # too, and a single shared list let a side print flush the main
        # turn's partial line (or vice versa) mid-way.
        self._local = threading.local()

    @property
    def _buf(self) -> list[str]:
        buf = getattr(self._local, "buf", None)
        if buf is None:
            buf = self._local.buf = []
        return buf

    def write(self, s):
        if not s:
            return 0
        self._buf.append(s)
        if "\n" in s:
            self.flush()
        return len(s)

    def writable(self):
        return True

    def flush(self):
        buf = self._buf
        if buf:
            text = "".join(buf)
            buf.clear()
            # R279: side-channel prints (a side-safe /command's output) get
            # their own non-merging entry and leave the running turn's think
            # row alone — the same two rules R254c/d established for
            # quick_ask, which `append()` breaks.
            if self._tui._on_side_thread():
                self._tui.append_side(text)
            else:
                self._tui.append(text)

    def isatty(self):
        return True   # colors.py and friends keep emitting ANSI


class _ModeCompleter(Completer):
    """Dispatches Tab-completion by input mode: `/`-command completion in
    prompt mode (SlashCompleter), filesystem-path completion in bash mode
    (PathCompleter) — so e.g. `cd Xxx<Tab>` completes a matching directory
    the same way a real shell would. `/nano <file>` gets the same
    path-completion treatment in prompt mode (bug fix, R117): SlashCompleter
    only ever completes the command name itself — it returns nothing once
    the text has a space in it (`get_completions`'s `" " in text` guard) —
    so `/nano some-file<Tab>` never offered a single path, unlike `cd` in
    bash mode right next to it."""

    def __init__(self, tui, slash_completer):
        self._tui = tui
        self._slash = slash_completer
        self._path = PathCompleter(get_paths=lambda: [self._tui._bash_cwd])
        self._cwd_path = PathCompleter()   # /nano resolves against the real cwd, not _bash_cwd

    def get_completions(self, document, complete_event):
        if self._tui._bash_mode:
            # PathCompleter treats the WHOLE text before the cursor as the
            # path to complete, so `cd Xxx` must be narrowed to just the
            # trailing word ("Xxx") first — same as a real shell only
            # completing the token under the cursor, not the full command
            # line.
            text = document.text_before_cursor
            word = text.rsplit(None, 1)[-1] if text.strip() else ""
            yield from self._path.get_completions(
                document.__class__(word, len(word)), complete_event)
            return
        text = document.text_before_cursor
        if text.startswith("/nano "):
            word = text[len("/nano "):]
            yield from self._cwd_path.get_completions(
                document.__class__(word, len(word)), complete_event)
            return
        yield from self._slash.get_completions(document, complete_event)


class TuiFrontend(ui.TerminalFrontend):
    """TerminalFrontend already writes everything through sys.stdout /
    input(), which the TUI redirects — overridden here: ask_secret (hidden
    input in the pinned field) and thinking (collapsed clickable block
    instead of an inline marker, à la Copilot)."""

    def __init__(self, tui, **kw):
        super().__init__(**kw)
        self._tui = tui
        self._reset_token_counters()

    def _reset_token_counters(self) -> None:
        self._turn_think_rows = []     # R455: this turn's timed rows
        self._answered = False         # R455: did the model send anything back?
        self._live_in = 0
        self._live_out = 0
        self._stream_len = 0
        self._think_len = 0

    def ask_secret(self, label: str) -> str:
        return self._tui.ask(label, secret=True)

    def begin_turn(self) -> None:
        super().begin_turn()
        self._reset_token_counters()
        self._tui.set_phase("thinking")
        self._tui.set_running_note("")

    def on_request(self) -> None:
        # every LLM request (each tool round too) gets its own timed row in
        # the chat, mirroring the toolbar's phase+elapsed — even for models
        # that never stream thinking tokens
        self._tui.set_phase("thinking")
        row = self._tui.begin_think(live=self.show_thinking)
        if row is not None:
            self._turn_think_rows.append(row)

    def end_turn(self) -> None:
        super().end_turn()
        if not self._answered and self._turn_think_rows:   # R455 (#26)
            self._tui.drop_empty_think_rows(self._turn_think_rows)
        self._tui.finish_think()
        tag = self._final_token_tag()
        if tag:
            self._tui.append(dim(f" {tag}\n"))
        self._reset_token_counters()
        # R102 safety net: a secret-challenge "stop" mid-tool returns from
        # run_turn without ever calling on_tool_result for that call, which
        # would otherwise leave a stale "running: …" note stuck in the
        # status bar for the rest of the session. end_turn() always fires
        # exactly once per turn regardless of how it ended, so it's the
        # right place to guarantee this gets cleared.
        self._tui.set_running_note("")

    def on_think(self, chunk: str) -> None:
        self.think_buffer += chunk            # /copy-last still works
        self._answered = True
        self._think_len += len(chunk)
        self._tui.think_chunk(chunk, live=self.show_thinking)

    def on_text(self, chunk: str) -> None:
        self._tui.finish_think()              # answer starts → close the block
        self._tui.set_phase("generating")
        self._think_marker_shown = False      # never let the marker logic fire
        self._answered = True
        self._stream_len += len(chunk)
        super().on_text(chunk)
        if self.render_md:
            self._tui.set_stream_tail(self._mdbuf)            # R297

    def on_usage(self, input_tokens: int, output_tokens: int) -> None:
        self._answered = True
        self._live_in += input_tokens
        self._live_out += output_tokens
        self._tui.invalidate_status()

    def invalidate_status(self) -> None:
        """R154: the engine's context gauge moved (a tool result was just
        counted) — repaint the status bar. `Tui.invalidate_status` is already
        exception-proof and safe off the event-loop thread."""
        self._tui.invalidate_status()

    def on_tool_start(self, name: str, args: dict) -> None:
        # R102: label the status bar with what's actually running instead
        # of leaving it on "thinking…" for the whole duration — see
        # Tui.set_running_note. The chat-pane echo (super().on_tool_start)
        # is unchanged; this only adds the status-bar side of it.
        label = _RUNNING_COMMAND_TOOLS.get(name)
        if label:
            cmd = " ".join(str(args.get("command", "")).split())
            if len(cmd) > _RUNNING_NOTE_MAX:
                cmd = cmd[:_RUNNING_NOTE_MAX - 1] + "…"
            self._tui.set_running_note(f"{label}: {cmd}" if cmd else f"{label} a command…")
        self._answered = True
        super().on_tool_start(name, args)

    def on_tool_result(self, name: str, output: str) -> None:
        if name in _RUNNING_COMMAND_TOOLS:
            self._tui.set_running_note("")
        if not self._tui._has_checkpoints and name in tools.NEEDS_APPROVAL:
            # cheap once this flips True (never re-checked); see __init__.
            # R181: NOT just `rewind.head()` — a mutation whose target is
            # outside the checkpointed tree (e.g. a Desktop file) leaves
            # that None forever, hiding the button even though the R181
            # per-file snapshot means there IS something to undo.
            # `undo_preview` checks both.
            self._tui._has_checkpoints = rewind.undo_preview(cwd=".")[0] != "none"
        super().on_tool_result(name, output)

    def _estimated_out(self) -> int:
        # _stream_len and _think_len are already character counts, not text.
        return (self._stream_len + self._think_len) // 4

    @staticmethod
    def _fmt(n: int) -> str:
        return ui.fmt_token_count(n)

    def live_token_tag(self) -> str:
        """Best-known token counts for the live status bar."""
        parts = []
        if self._live_in:
            parts.append(f"↑{self._fmt(self._live_in)}")
        out = max(self._live_out, self._estimated_out())
        if out:
            parts.append(f"↓{self._fmt(out)}")
        return " ".join(parts)

    def _final_token_tag(self) -> str:
        """Final tag appended to the response; uses real usage only."""
        parts = []
        if self._live_in:
            parts.append(f"↑{self._fmt(self._live_in)}")
        if self._live_out:
            parts.append(f"↓{self._fmt(self._live_out)}")
        return " ".join(parts)


# R171/I9: this is an accident log (crash tracebacks), not a record
# Aurora's "keep everything forever" policy (R20) was ever meant to cover —
# that's the session JSONL's job, by design. With no cap it grows without
# bound on a machine that crashes often.
_CRASH_LOG_CAP = 1_000_000


def _truncate_crash_log(log_path: Path, cap: int = _CRASH_LOG_CAP) -> None:
    """Keep only the last `cap` bytes of the TUI crash log.

    R250: SEEKS to the tail rather than reading the whole file and slicing
    it. R240 found this exact shape in `rewind.snapshot_before_write` — a cap
    that allocates everything it exists to refuse. A 500MB log (which is what
    an app crashing in a loop writes) meant a 500MB read to keep 1MB, inside
    the handler that runs BECAUSE something already went wrong.

    Module-level, not a closure inside `run()`'s exception handler, so the
    bound is reachable from a test without standing up an Application."""
    try:
        size = log_path.stat().st_size
        if size <= cap:
            return
        with open(log_path, "rb") as f:
            f.seek(size - cap)
            data = f.read()
        log_path.write_bytes(data)
    except OSError:
        pass


class Tui:
    def __init__(self, engine: Engine, debug: bool = False):
        self.engine = engine
        self._debug = debug          # --debug: tint chat green, status bar pink
        self._chat: list = []        # str | think dict
        self._cache: list = []       # per-entry (fragments, nlines) | None
        # R205: per-entry line count, parallel to _chat/_cache, invalidated by
        # the same `_dirty(i)` that invalidates the render cache — so it stays
        # derived from the entries themselves (the drift-free property
        # `_evict_locked` insists on) without rescanning their bytes.
        self._line_counts: list = []
        self._text_cache = None      # flattened fragments for the whole chat
        self._offsets: list = []     # R96b: _offsets[i] = (fragment index,
        # line count) where entry i starts inside _text_cache — lets a rebuild
        # truncate to any dirty entry in O(1) instead of re-flattening
        self._dirty_from: int | None = None   # lowest entry needing a re-parse
        # R289: `_text_cache` split into LINES, maintained incrementally —
        # the chat control reads these instead of letting prompt_toolkit
        # re-split the whole transcript every frame. `_line_starts[i]` is
        # (fragment index, char offset) where line i begins; `_split_line`
        # is the first line that must be recomputed (a large sentinel when
        # everything is current).
        self._tail_entry = None    # R297: provisional unfinished-line entry
        self._lines: list = []
        self._line_starts: list = []
        self._split_line = 0
        self._clock_key = None       # R95j: displayed second of live think rows
        self._nlines = 0
        self._follow = True          # stick to the tail until the user scrolls
        self._scroll_y = 0
        self._lock = threading.Lock()

        self._inbox: queue.Queue[str] = queue.Queue()   # submitted lines
        # R245: a `!` bash command typed while the main worker is busy (a
        # long run_command, a model turn) used to just queue behind it —
        # the exact "is my download done yet?" question this exists to
        # answer couldn't even be asked until the download's own tool call
        # returned. Its own queue + worker so it runs CONCURRENTLY with
        # whatever the main worker is doing, instead of behind it.
        #
        # R253 widened what may ride it, from `!` bash only to three kinds,
        # so entries are now ("bash"|"cmd"|"ask", payload) rather than a bare
        # command string. A tag, not a prefix: a bash command can itself
        # start with `/` (`/usr/bin/ls`) or `!`, so no prefix character can
        # tell the three apart without ambiguity. What may NOT ride it is
        # unchanged in spirit — anything that would give `engine.messages`
        # or the session a second writer stays on the main inbox (see
        # `ui.SIDE_SAFE_COMMANDS` for the exact test).
        self._side_inbox: queue.Queue[tuple[str, str]] = queue.Queue()
        self._side_busy = False
        # R254i: a side turn is a network call that can stream for minutes,
        # and it had no stop at all — `fe.cancel_event` belongs to the turn,
        # and Esc-Esc only ever offered to cancel that. R246 already settled
        # this shape for background jobs ("a job that was started could not
        # be stopped short of it finishing on its own or the whole process
        # exiting"); the same standard applies here.
        self._side_cancel = threading.Event()
        # R257: WHICH kind of work the side channel is running ("" when
        # idle). `_side_busy` alone can't answer "is this cancellable?" —
        # only a quick-ask polls `_side_cancel`.
        self._side_kind = ""
        # R253: the input line is single-slotted — `_question`/`_menu_options`
        # /`_saved_draft` are one each and `_answers` is one queue — so two
        # threads prompting at once corrupt both prompts (the R142a shape,
        # already survived once). This serializes the whole input line, held
        # for the DURATION of a prompting command, not just one `ask()`.
        # Reentrant because a single command legitimately prompts more than
        # once (`/model` on a keyless provider: picker, then key prompt).
        self._prompt_lock = threading.RLock()
        # per-thread opt-out: the side worker must never BLOCK waiting for
        # the input line (it would park behind a turn's approval gate for as
        # long as the human ignores it), so it marks its own thread and takes
        # a refusal instead. The main worker leaves it unset and keeps
        # today's blocking behaviour.
        self._prompt_nowait = threading.local()
        # R253: a model picked by `/model` on the side channel, applied when
        # the running turn ends — switching mid-turn would change the model
        # under a request already in flight. (None = nothing pending.)
        self._pending_model: dict | None = None
        # R254b: `_defer_model` (side thread) checks `_busy` then parks;
        # `_apply_pending_model` (worker thread) takes and clears. Unlocked,
        # a park landing just after the take is never applied — the user is
        # told "will switch when this finishes", it finishes, and nothing
        # happens until some later, unrelated line ends.
        self._model_lock = threading.Lock()
        self._answers: queue.Queue[str] = queue.Queue() # question-mode replies
        self._question: str | None = None
        self._secret = False
        self._menu_prompt: str | None = None   # select()-mode: arrow-key menu
        self._menu_options: list[tuple[str, str]] | None = None
        self._menu_index = 0
        # set only for a menu opened via _open_ui_menu (Esc-Esc quit/leave-
        # bash) — resolved by calling this back directly instead of the
        # answers queue, since nothing is blocked waiting on select_menu()
        self._menu_on_select: object = None
        # R155: selection text captured when the copy button is clicked,
        # because opening the menu resets the input buffer and would destroy
        # it — see _copy_menu_click.
        self._copy_menu_sel = ""
        # /undo status-bar button (feature request, 2026-07-27): shown once
        # the FIRST checkpoint exists for this project, never hidden again
        # this session. Checked lazily (on a tool result, not on every
        # render — status() runs on a 0.5s ticker) and only while still
        # False, so this costs at most one `rewind.head()` subprocess call
        # per session, not one per render.
        self._has_checkpoints = False
        self._bash_mode = False      # `!` on an empty prompt → persistent bash
        # R452: each `!` command runs in a fresh bash; its final directory and
        # environment are read back into this and handed to the next one
        # (`bashmode.run`). `_bash_cwd` is a view of `.cwd`.
        self._bash_state = bashmode.initial_state(os.getcwd())
        self._last_bash_output = ""   # captured stdout+stderr of the last
        self._last_bash_at = 0.0      # `!` command, for "copy last" (R109)
        self._last_llm_at = 0.0       # timestamp of the last LLM turn, so
        # "copy last" knows which of the two happened more recently
        self._editor: dict | None = None   # {"path": Path, "original": str}
        # while set — /nano (R110): the chat area shows an editable buffer
        # instead of the transcript, the input line is hidden, and the
        # status bar swaps to save/close/save-and-close buttons. Built once
        # in _build_app (self._editor_area); this dict is just "is it open"
        # + what to diff/write against.
        self._nano_dirty_cache: bool | None = None   # None = needs recompute.
        # _nano_dirty() is read on every status-bar render (every keystroke,
        # every 0.5s ticker tick, every scroll) — a full buffer-vs-original
        # string compare on each of those for a near-1MB file is real,
        # repeated work for a value that only actually changes once per
        # edit. The buffer's own on_text_changed invalidates this; recompute
        # happens at most once per change, not once per render (same idea as
        # _live_clock_key's "only reparse when the displayed value could
        # actually differ").
        # R125c: "close" while dirty must not discard unsaved edits on the
        # first click — every other risky action in the TUI (quit, leave-
        # bash) confirms first; nano's close button was the one silent
        # exception, and it's the ONLY way out of the editor (no key
        # binding). Armed by the first click, consumed (closes for real) by
        # the second; any further edit, a save, or actually closing all
        # disarm it — see _nano_close_click/_nano_save/_nano_close.
        self._nano_close_confirm = False
        self._exit_confirm = False   # Esc while idle → "exit? [y/N]"
        # generic double-Esc-within-2s confirm gesture, shared by cancel/
        # bash-exit/quit: kind of the pending action ("cancel"|"bash"|"exit")
        # + when it was armed, so a stale/expired first press never counts
        self._esc_armed: str | None = None
        self._esc_armed_at = 0.0
        self._busy = False           # a turn/command is running in the worker
        self._phase = ""             # thinking / generating / working
        # R102: short label shown INSTEAD of _phase while a shell command
        # (run_command/wait_until) is actually executing — see set_running_note
        self._running_note = ""
        self._busy_since = 0.0
        self._spin = 0
        self._ui_thread: threading.Thread | None = None
        self._sel_anchor: tuple | None = None   # (line, col) of MOUSE_DOWN
        self._sel: tuple | None = None           # normalized ((y,x),(y,x)) — live drag
        self._sel_frozen: tuple | None = None    # finished selection, stays
        # highlighted and offers "copy selected" on the status bar until
        # copied or a new drag starts
        self._sel_notice: tuple = ("", 0.0)      # ("copied …", monotonic ts)
        # R212: last distinct status-render failure, so the bar reports it
        # once instead of every frame. See `status()`'s handler.
        self._status_error: str | None = None
        self._input_click_at = 0.0   # R135a: last left MOUSE_UP in the prompt,
        # for the double-click gesture (monotonic)
        # last plain left click in the CHAT pane: (monotonic ts, line, col),
        # for the double-click-a-word gesture (see `chat_double_click`)
        self._chat_click: tuple | None = None
        self._open_think = False     # a live (undone) think row exists
        # R171/P3: object refs (not indices — `_evict_locked` drops from the
        # FRONT of `_chat`, which would shift any stored index) to every
        # currently-open think row, maintained at create/close time so
        # `_live_clock_key` never has to walk the whole scrollback to find
        # the almost-always-0-or-1 open rows.
        self._open_think_items: list = []
        self._saved_draft = ""       # input text preserved across challenges
        self._help_visible = False
        self._help_text = ANSI(ui.TUI_HELP).__pt_formatted_text__()   # R455 (#28)

        self.fe = TuiFrontend(
            self,
            show_thinking=bool(engine.runtime.get("show_thinking", False)),
            render_md=bool(engine.runtime.get("render_markdown", True)))

        self._build_app()

    # ── chat buffer (plain strings + collapsible thinking entries) ────────
    # Rendering is cached PER ENTRY (parsed fragments + line count): a long
    # session appends thousands of chunks, and re-parsing the whole ANSI
    # transcript on every append is O(n²) over the session. Small consecutive
    # strings merge into one entry so the entry list stays short. `_cache[i]`
    # is (frags, nlines) or None when entry i needs a re-parse.
    #
    # R96b: the per-entry cache alone was not enough. The FLATTENED list was
    # thrown away on every append too, so each frame re-concatenated every
    # fragment in the session — 34ms/frame at 4MB of scrollback, growing for
    # as long as the session runs. Appends always land on the LAST entry, so
    # `_dirty_from` records the lowest changed index and the rebuild resumes
    # from there; the flatten is now proportional to what actually changed.
    _MERGE_LIMIT = 4096

    def _dirty(self, i: int) -> None:
        """Mark entry i for a re-parse and remember the lowest dirty index —
        the next render re-flattens only from there (R96b)."""
        self._cache[i] = None
        self._line_counts[i] = None      # R205
        self._dirty_from = i if self._dirty_from is None \
            else min(self._dirty_from, i)

    # R152: scrollback bound. `_fragments()` itself is flat in session length
    # (R96b did that), but the list it returns is handed WHOLE to
    # prompt_toolkit's FormattedTextControl, whose `create_content` splits and
    # copies every line and hashes every fragment BEFORE its own content cache
    # is consulted — so that half is unavoidably linear and nothing Aurora
    # caches can help. Measured after R148 (fragments ≈ lines):
    #
    #     4.4k lines  9ms/frame     17.7k lines  24ms
    #     8.8k lines 13ms/frame     35.4k lines  44ms   70.8k lines  86ms
    #
    # Every frame, and `append()` invalidates per streamed chunk. At 10k the
    # app still has real headroom (~70fps); past ~35k it visibly degrades.
    # A cap is the only lever, and it is what every terminal emulator does.
    _SCROLLBACK_MAX_LINES = 10_000
    _SCROLLBACK_KEEP_LINES = 8_000

    @staticmethod
    def _entry_lines(item) -> int:
        """Approximate rendered line count for one `_chat` entry. Approximate
        is fine — this decides when to trim a 10k-line backlog, not layout."""
        if isinstance(item, str):
            return item.count("\n") + 1
        # a think/bash_output block also renders a header row (and think a
        # closing clock line), so bias slightly high rather than low
        return (item.get("text") or "").count("\n") + 2

    def _entry_line_count(self, i: int) -> int:
        """R205: `_entry_lines` for entry i, memoised in `_line_counts`.

        The cache is filled lazily and cleared by `_dirty(i)` — the same call
        that invalidates the render cache, and already made at every point an
        entry's text changes — so a stale count is not reachable without also
        leaving a stale rendering, which the render path would surface loudly."""
        n = self._line_counts[i]
        if n is None:
            n = self._line_counts[i] = self._entry_lines(self._chat[i])
        return n

    def _total_lines(self) -> int:
        # fill only the holes, then let `sum` run at C level over the list —
        # a generator calling a method per entry costs more than the adds do
        counts = self._line_counts
        for i, n in enumerate(counts):
            if n is None:
                counts[i] = self._entry_lines(self._chat[i])
        return sum(counts)

    def _evict_locked(self) -> int:
        """Drop oldest entries once the transcript passes
        `_SCROLLBACK_MAX_LINES`, down to `_SCROLLBACK_KEEP_LINES`. Caller holds
        `self._lock`. Returns entries dropped.

        Called only when a NEW entry is created, never on a merge into the
        last one — so the sum here runs about once per `_MERGE_LIMIT` of
        output, not per streamed chunk. Recomputing the total from the entries
        themselves each time (rather than maintaining a running counter across
        four append sites) keeps it drift-free.

        R205: still recomputed, but from MEMOISED per-entry counts. The sum
        used to call `_entry_lines` on every entry, and that does
        `text.count("\\n")` over the entry's whole text — so each new entry
        rescanned every byte of the transcript, and a session that creates
        entries rather than merging into one (tool results, notices, think
        rows) was quadratic in total bytes. Measured on entries just over
        `_MERGE_LIMIT`: 2.1ms per new entry at 2k entries, 8.1ms at 12k,
        against 1.2us when text merges — 96 SECONDS to append 12k entries.
        With the memo it is an int sum over ~5k cached values.

        The drift-free property is unchanged: counts are still derived from
        the entries, just not re-derived when nothing changed — `_dirty(i)`
        clears the memo at every point an entry's text is mutated.

        Trimming shifts every absolute line coordinate, so the flattened
        caches are dropped wholesale and any selection is INVALIDATED rather
        than remapped: a live drag or a frozen "copy selected" range is
        cheap to redo and easy to get subtly wrong. The full re-flatten this
        forces costs one frame's worth of work, amortized over the ~2k lines
        between the high and low marks."""
        total = self._total_lines()
        if total <= self._SCROLLBACK_MAX_LINES:
            return 0
        dropped = lines_gone = 0
        # never drop the newest entry — think_chunk/append hold a reference to
        # it and keep writing into it
        while len(self._chat) > 1 and total > self._SCROLLBACK_KEEP_LINES:
            total -= self._entry_line_count(0)
            if self._cache and self._cache[0] is not None:
                lines_gone += self._cache[0][1]          # rendered lines, what _scroll_y counts
            del self._chat[0]
            if self._cache:
                del self._cache[0]
            if self._line_counts:
                del self._line_counts[0]   # R205: stays parallel to _chat
            dropped += 1
        if dropped:
            self._text_cache = None      # force a full re-flatten
            self._offsets = []
            self._nlines = 0
            self._dirty_from = None
            self._sel = self._sel_frozen = self._sel_anchor = None
            # R697: click handlers close over their entry's index, and a held
            # scroll position is a line number: both shift with the entries
            for j in range(len(self._cache)):
                self._cache[j] = None
            self._scroll_y = max(0, self._scroll_y - lines_gone)
        return dropped

    def append(self, s: str) -> None:
        # R171: R170l stripped OSC/DCS/APC/PM/SOS only from bash_output, on
        # the reasoning that model output is "trusted-ish" — but a
        # compromised or prompt-injected model can put an OSC 52 clipboard
        # write (or a window-title/DCS payload) in its own reply just as
        # easily as a subprocess can, and this is the path that reply
        # renders through. Same strip, same CSI-colors-untouched behavior.
        s = _strip_dangerous_escapes(s)
        with self._lock:
            # R297: real output supersedes the provisional stream tail —
            # remove it first so this text lands where the tail was
            self._drop_tail_locked()
            # plain output (tool start/result, notices) means the request
            # moved past its thinking phase — close the live row, or a
            # tool-only round (no on_text) leaves it "thinking…" forever
            self._close_think_locked()
            if (self._chat and isinstance(self._chat[-1], str)
                    and len(self._chat[-1]) < self._MERGE_LIMIT):
                self._chat[-1] += s
                self._dirty(len(self._chat) - 1)
            else:
                self._chat.append(s)
                self._cache.append(None)
                self._line_counts.append(None)
                self._dirty(len(self._chat) - 1)
                self._evict_locked()          # R152
        try:
            self.app.invalidate()
        except Exception:
            pass

    def _drop_tail_locked(self) -> None:
        """R297: remove the provisional stream-tail entry, if any. Caller
        holds `self._lock`. Entries after it (rare: side output) shift down
        one index, so their render caches — whose click handlers close over
        their index — are rebuilt along with the flatten from here."""
        tail = self._tail_entry
        if tail is None:
            return
        self._tail_entry = None
        for i in range(len(self._chat) - 1, -1, -1):
            if self._chat[i] is tail:
                del self._chat[i]
                del self._cache[i]
                del self._line_counts[i]
                for j in range(i, len(self._cache)):
                    self._cache[j] = None
                    self._line_counts[j] = None
                self._dirty_from = i if self._dirty_from is None \
                    else min(self._dirty_from, i)
                return

    def set_stream_tail(self, text: str) -> None:
        """R297: show the streamed-but-unfinished line NOW. Markdown renders
        whole lines only, so `on_text` holds the partial tail back — a model
        writing a long paragraph showed nothing at all for seconds (every
        token of it buffered), which reads as a stalled stream. The tail is
        drawn raw as the last entry and replaced the moment the line
        completes (`append` drops it first)."""
        text = _strip_dangerous_escapes(text)
        with self._lock:
            tail = self._tail_entry
            if not text:
                self._drop_tail_locked()
            elif tail is not None and self._chat and self._chat[-1] is tail:
                tail["text"] = text
                self._dirty(len(self._chat) - 1)
            else:
                self._drop_tail_locked()
                tail = self._tail_entry = {"kind": "tail", "text": text}
                self._chat.append(tail)
                self._cache.append(None)
                self._line_counts.append(None)
                self._dirty(len(self._chat) - 1)
        try:
            self.app.invalidate()
        except Exception:
            pass

    def append_side(self, text: str) -> None:
        """R254c/d: a side-channel answer, as ONE discrete entry.

        Two things `append()` does are wrong for output that did not come
        from the running turn:

        - It MERGES into the previous string entry while that entry is small.
          Two threads streaming at once therefore interleave character by
          character in a single entry — a turn streaming "MAIN ANSWER" while
          a side turn streams "side answer" renders as
          `MsAiIdNe  AaNnSsWwEeRr`. Measured, not hypothetical.
        - It calls `_close_think_locked()`, on the sound reasoning that plain
          output means *this request* moved past thinking. That inference
          belongs to the turn's own output. From the side channel it is
          simply false: it freezes the running turn's live clock and marks
          its row done, so the next reasoning chunk opens a SECOND row and
          one request's thinking renders as several with restarted timers.

        So: its own entry kind (never merged, like `bash_output`), appended
        whole rather than streamed, and the think row left alone."""
        text = _strip_dangerous_escapes(text)
        with self._lock:
            self._chat.append({"kind": "side", "text": text})
            self._cache.append(None)
            self._line_counts.append(None)
            self._dirty(len(self._chat) - 1)
            self._evict_locked()          # R152
        try:
            self.app.invalidate()
        except Exception:
            pass

    def clear_screen(self) -> None:
        """Bash-mode `clear`/`cls` (R116): a real terminal's `clear` resets
        the visible screen, but here stdout is captured by `subprocess.run`
        (not connected to a tty), so running it for real just prints a
        useless escape-sequence blob into the transcript. Emulate the intent
        instead — wipe the chat scrollback itself.

        Bug fix: clearing `_chat`/`_cache` alone left `_text_cache` (the
        flattened fragments `_fragments()` actually renders) untouched —
        `_rebuild_locked` only re-flattens when `_dirty_from is not None or
        _text_cache is None` (R96b's fast path), so with `_dirty_from` reset
        to `None` the stale pre-clear screen kept rendering forever.
        `_text_cache = None` forces the full rebuild, which is cheap here
        since `_chat` is empty."""
        with self._lock:
            self._chat.clear()
            # R257: the rows are gone, so the flag saying one is open has to
            # go with them. R254c made `begin_think` TRUST that flag (it
            # returns early when a row is open but no longer last), so a
            # stale True here means the next request opens no timed row at
            # all. It self-heals on the next `append()`, which is why this is
            # a one-line guard rather than a reported bug — but a flag that
            # outlives the state it describes is the bug, not the symptom.
            self._open_think_items = []
            self._open_think = False
            self._tail_entry = None                           # R297
            self._cache.clear()
            self._line_counts.clear()
            self._dirty_from = None
            self._text_cache = None
            self._offsets = []
            self._nlines = 0
            self._sel = self._sel_frozen = self._sel_anchor = None   # R697: its text is gone
            self._follow, self._scroll_y = True, 0
        try:
            self.app.invalidate()
        except Exception:
            pass

    @property
    def _bash_cwd(self) -> str:
        return self._bash_state.cwd

    @_bash_cwd.setter
    def _bash_cwd(self, path: str) -> None:
        env = dict(self._bash_state.env)
        env["PWD"] = path
        self._bash_state = bashmode.ShellState(cwd=path, env=env)

    @property
    def _bash_mode(self) -> bool:
        return self.__dict__.get("_bash_mode_on", False)

    @_bash_mode.setter
    def _bash_mode(self, on: bool) -> None:
        """R452: prompts and shell commands keep separate up-arrow histories
        (`input_history`, `bash_history`): one shared history recalled old
        prompts in bash mode, where Enter ran them as shell commands, and
        `ls` in prompt mode, where it went to the model. Every way into or
        out of bash mode sets this, so the swap happens in one place."""
        on = bool(on)
        changed = on != self.__dict__.get("_bash_mode_on", False)
        self.__dict__["_bash_mode_on"] = on
        histories = self.__dict__.get("_histories")
        if not changed or not histories or not hasattr(self, "input"):
            return
        buf = self.input.buffer
        buf.history = histories["bash" if on else "prompt"]
        # reset() re-reads the history on the next repaint; keep any draft
        buf.reset(Document(buf.text, buf.cursor_position))

    def _on_side_thread(self) -> bool:
        """R279: is the caller the side worker (R245/R253)? It marks itself
        via `_prompt_nowait`, the same thread-local R253 uses for the input
        line."""
        return bool(getattr(self._prompt_nowait, "on", False))

    def append_bash_output(self, text: str) -> None:
        """Bash-mode command output (R10) — same rendering path as
        append(), but tagged as its own entry kind (not merged into a plain
        string entry) so _entry_fragments can linkify filenames within it
        (R110) without doing that anywhere else in chat (LLM prose, etc.).
        R170l: raw subprocess output, so it's the one entry kind stripped
        of OSC/DCS/APC/PM/SOS control sequences before storage — see
        `_strip_dangerous_escapes`."""
        text = _strip_dangerous_escapes(text)
        with self._lock:
            # R279: a side `!` command's output is not the turn's output —
            # it must not close the turn's live think row (R254c's rule)
            if not self._on_side_thread():
                self._close_think_locked()
            entry = {"kind": "bash_output", "text": text}
            self._chat.append(entry)
            self._cache.append(None)
            self._line_counts.append(None)
            self._dirty(len(self._chat) - 1)
            self._evict_locked()              # R152
        try:
            self.app.invalidate()
        except Exception:
            pass
        return entry

    def update_bash_output(self, entry: dict, text: str) -> None:
        """R452: replace the text of a `bash_output` entry while its command
        is still running (live output). An entry already evicted from the
        scrollback (R152) is left alone."""
        text = _strip_dangerous_escapes(text)
        with self._lock:
            for i in range(len(self._chat) - 1, -1, -1):
                if self._chat[i] is entry:
                    entry["text"] = text
                    self._dirty(i)
                    break
        try:
            self.app.invalidate()
        except Exception:
            pass

    def begin_think(self, live: bool = False) -> None:
        """Open this request's timed row ('✻ thinking… Ns') the moment the
        request starts — before (or without) any thinking tokens. `live`
        (/thinking toggle) starts it expanded so text streams visibly."""
        import time
        with self._lock:
            last = self._chat[-1] if self._chat else None
            if (isinstance(last, dict) and last.get("kind") == "think"
                    and not last["done"]):
                return None                 # this request's row already exists
            if self._open_think:            # R254c: open, just no longer last
                return None                 # (side output landed after it)
            row = {"kind": "think", "text": "", "open": live,
                  "done": False, "t0": time.monotonic(), "dt": 0}
            self._chat.append(row)
            self._open_think_items.append(row)
            self._cache.append(None)
            self._line_counts.append(None)
            self._dirty(len(self._chat) - 1)
            self._evict_locked()              # R152
            self._open_think = True
        self.app.invalidate()
        return row

    def drop_empty_think_rows(self, rows) -> None:
        """R455 (#26): remove these think rows if they never got any text, for a
        turn whose model never answered ("thought for 0s" above a connection
        error claims a reply that never started)."""
        with self._lock:
            ids = {id(r) for r in rows if isinstance(r, dict) and not r.get("text")}
            if not ids:
                return
            self._close_think_locked()
            first = None
            for i in range(len(self._chat) - 1, -1, -1):
                if id(self._chat[i]) in ids:
                    del self._chat[i]
                    del self._cache[i]
                    del self._line_counts[i]
                    first = i
            if first is None:
                return
            for j in range(first, len(self._cache)):
                self._cache[j] = None
                self._line_counts[j] = None
            self._dirty_from = first if self._dirty_from is None \
                else min(self._dirty_from, first)
        try:
            self.app.invalidate()
        except Exception:
            pass

    def _open_think_index_locked(self):
        """(index, row) of the request's still-open think row, or (-1, None).
        Caller holds `self._lock`.

        R254c: that row is normally `_chat[-1]`, which is why callers test
        that first — but it stops being last the moment side-channel output
        lands between two reasoning chunks, and continuing the request's own
        row then beats opening a second one with a restarted clock. Gated on
        the `_open_think` flag so the scan runs only when there is something
        to find, and it stops AT the row, so it walks only what was appended
        after it — normally nothing."""
        if not self._open_think:
            return -1, None
        for i in range(len(self._chat) - 1, -1, -1):
            item = self._chat[i]
            if (isinstance(item, dict) and item.get("kind") == "think"
                    and not item["done"]):
                return i, item
        return -1, None       # evicted (R152) — the caller opens a fresh row

    def think_chunk(self, chunk: str, live: bool = False) -> None:
        """Grow the current request's thinking block (create it if on_request
        didn't, e.g. under a plain frontend test); collapsed by default — a
        click on its header expands it."""
        with self._lock:
            idx = len(self._chat) - 1
            last = self._chat[idx] if self._chat else None
            if not (isinstance(last, dict) and last.get("kind") == "think"
                    and not last["done"]):
                idx, last = self._open_think_index_locked()   # R254c
            if last is None:
                import time
                last = {"kind": "think", "text": "", "open": live,
                        "done": False, "t0": time.monotonic(), "dt": 0}
                self._chat.append(last)
                self._open_think_items.append(last)
                self._cache.append(None)
                self._line_counts.append(None)
                self._evict_locked()          # R152
                self._open_think = True
                idx = len(self._chat) - 1
            # R204: the reasoning stream is model output, exactly like the
            # reply `append()` sanitizes — R171's argument ("a compromised or
            # prompt-injected model can put an OSC 52 in its own reply just as
            # easily as a subprocess can") is about the MODEL, not about which
            # of its two output channels carried it. This path was missed, so
            # a payload in `reasoning_content` reached `_chat` raw and was
            # copied out by /copy-all with it.
            last["text"] += _strip_dangerous_escapes(chunk)
            self._dirty(idx)          # R254c: not necessarily the last entry
        self.app.invalidate()

    def _close_think_locked(self) -> None:
        """Close EVERY open think row (normally at most one; sweeping all of
        them guarantees no stuck live clock can survive — a single leaked row
        would disable the render cache for the whole session)."""
        import time
        if not self._open_think:
            return
        now = time.monotonic()
        for i, item in enumerate(self._chat):
            if (isinstance(item, dict) and item.get("kind") == "think"
                    and not item["done"]):
                item["done"] = True
                item["dt"] = now - item.get("t0", now)
                # R204: one full-text pass now that the stream is complete —
                # defence in depth, not the mechanism. A sequence SPLIT across
                # two chunks is already handled upstream, because R198's
                # unterminated alternative is greedy to end-of-text: a chunk
                # ending mid-sequence has its partial introducer removed as it
                # arrives, so the continuation lands as ordinary text. This
                # pass exists so that stops being load-bearing on a detail of
                # another rule's greediness. Once per request, never per
                # chunk — re-scanning the accumulated text on every chunk
                # would be O(n²) over a 20k-token reasoning stream.
                item["text"] = _strip_dangerous_escapes(item["text"])
                self._dirty(i)
        self._open_think_items = []
        self._open_think = False

    def finish_think(self) -> None:
        with self._lock:
            self._close_think_locked()

    def _think_toggler(self, entry, index):
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP:
                with self._lock:
                    entry["open"] = not entry["open"]
                    self._dirty(index)
                self.app.invalidate()
                return None
            return NotImplemented
        return handler

    def _linkify_filenames(self, frags):
        """Second pass over already-URL-linkified fragments (bash-mode
        output only, see append_bash_output): splits out filenames matching
        _NANO_FILENAME_RE and makes each one clickable-to-edit via
        open_nano, resolved against the tracked bash cwd (R107) — same
        idea as _linkify_fragments for URLs, one level up."""
        out = []
        for f in frags:
            style, text = f[0], f[1]
            if style == "class:link" or len(f) > 2:
                out.append(f)          # already a URL/handled fragment
                continue
            pos = 0
            matched = False
            for m in _NANO_FILENAME_RE.finditer(text):
                matched = True
                if m.start() > pos:
                    out.append((style, text[pos:m.start()]))
                name = m.group(0)
                # R452 (#29): keep the name's own colour (`ls --color`) and
                # underline it, so "clickable" reads as a link rather than as
                # a file type; a name with no colour gets the link style
                link = f"{style} underline" if style.strip() else "class:link"
                out.append((link, name, self._nano_filename_click(name)))
                pos = m.end()
            if not matched:
                out.append(f)
            elif pos < len(text):
                out.append((style, text[pos:]))
        return out

    def _nano_filename_click(self, name: str):
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP:
                self.open_nano(Path(self._bash_cwd) / name)
                self.app.invalidate()
        return handler

    def _entry_fragments(self, item, index):
        if isinstance(item, str):
            return _linkify_fragments(
                _merge_char_runs(ANSI(item).__pt_formatted_text__()))
        if isinstance(item, dict) and item.get("kind") == "bash_output":
            frags = _linkify_fragments(
                _merge_char_runs(ANSI(item["text"]).__pt_formatted_text__()))
            return self._linkify_filenames(frags)
        if isinstance(item, dict) and item.get("kind") in ("side", "tail"):
            # R254c/d: its own kind purely so it can never be merged into a
            # neighbouring string entry — rendered like ordinary chat text
            return _linkify_fragments(
                _merge_char_runs(ANSI(item["text"]).__pt_formatted_text__()))
        if isinstance(item, dict) and item.get("kind") == "queued":       # R640
            if item["done"]:
                return [("class:think.header", "  (queued line)"), ("", "\n")]
            return [("class:think.header", "  (queued as the next prompt — "),
                    ("class:think.header underline",
                     "click here, or Ctrl+G, injects into the running turn instead",
                     self._queued_click(item)),
                    ("class:think.header", ")"), ("", "\n")]
        import time
        secs = int(item["dt"] if item["done"]
                   else time.monotonic() - item.get("t0", time.monotonic()))
        state = (f"thinking… {_fmt_secs(secs)}" if not item["done"]
                 else f"thought for {_fmt_secs(secs)}")
        if item["text"]:      # expandable — same header info as the toolbar
            arrow = "▾" if item["open"] else "▸"
            hint = "click to hide" if item["open"] else "click to read"
            frags = [("class:think.header underline",
                      f"{arrow} {state} — {hint}",
                      self._think_toggler(item, index)),
                     ("", "\n")]
            if item["open"]:
                frags.append(("class:think.body",
                              item["text"].rstrip("\n") + "\n"))
        else:                 # no thinking tokens (yet) — timed row only
            frags = [("class:think.header", f"✻ {state}"), ("", "\n")]
        return frags

    def _live_clock_key(self):
        """The whole-second value each live think row currently displays.

        A live row's header carries a running clock, so its fragments really
        do go stale — but only once per SECOND, while `_fragments` runs on
        every render: the 0.5s ticker, every keystroke, every mouse move,
        every status invalidate. Rebuilding the entire transcript on all of
        them (R95j) is work proportional to the whole scrollback for a clock
        that mostly hasn't changed. Keying on the displayed second rebuilds
        exactly when the display would differ.
        """
        import time
        now = time.monotonic()
        # R171/P3: was `for item in self._chat` — O(scrollback) per render
        # (every keystroke, every 0.5s ticker tick, every mouse move) to find
        # rows that are almost always 0 or 1 and always near the tail.
        # `_open_think_items` is maintained at create/close time instead.
        return tuple(int(now - item.get("t0", now))
                     for item in self._open_think_items if not item["done"])

    def _rebuild_locked(self) -> None:
        """Re-flatten `_text_cache` from the lowest dirty entry onward (R96b).

        `_offsets[i]` is (fragment index, line count) at the point entry i
        begins, so truncating to a dirty index is a `del` on the tail rather
        than a full re-concatenation. Callers hold `self._lock`; the list is
        mutated in place, which is safe because every reader of
        `_text_cache` (`_render_fragments`, `_sel_text`) runs on the UI
        thread — the worker only ever marks entries dirty.
        """
        start = 0 if self._text_cache is None else max(self._dirty_from or 0, 0)
        self._dirty_from = None
        if start == 0:
            self._text_cache, self._offsets, total = [], [], 0
            self._split_line = 0                                  # R289
        elif start >= len(self._offsets):
            # nothing already-flattened changed (the common case: a brand new
            # entry was appended) — resume at the end of what we have
            start, total = len(self._offsets), self._nlines
            # R289: the last line may be continued by what gets appended
            self._split_line = min(self._split_line,
                                   max(len(self._lines) - 1, 0))
        else:
            fo, total = self._offsets[start]
            # R289: lines before the one this entry starts on are unchanged
            self._split_line = min(self._split_line, total)
            del self._text_cache[fo:]
            del self._offsets[start:]
        out = self._text_cache
        for i in range(start, len(self._chat)):
            self._offsets.append((len(out), total))
            cached = self._cache[i]
            if cached is None:
                frags = self._entry_fragments(self._chat[i], i)
                nl = sum(f[1].count("\n") for f in frags)
                cached = self._cache[i] = (frags, nl)
            out += cached[0]
            total += cached[1]
        self._nlines = total

    def _fragments(self):
        with self._lock:
            if self._open_think:
                key = self._live_clock_key()
                if key != self._clock_key:
                    # the displayed second moved — re-parse only the live
                    # rows (they are normally just the tail one), not the
                    # whole transcript
                    self._clock_key = key
                    for i, item in enumerate(self._chat):
                        if (isinstance(item, dict) and item.get("kind") == "think"
                                and not item["done"]):
                            self._dirty(i)
            if self._dirty_from is not None or self._text_cache is None:
                self._rebuild_locked()
            return self._text_cache

    # ── drag-select → "copy selected" button (R48) ─────────────────────────
    def _unpad(self, pos: tuple) -> tuple:
        """Mouse positions are content coords, and the rendered content is
        top-padded on a short transcript (`_render_fragments` prepends blank
        rows) — selections are stored in UNPADDED text coords so `_sel_text`
        indexes the real transcript, and `_render_fragments` shifts them back
        by the pad when overlaying."""
        return (max(0, pos[0] - self._pad()), pos[1])

    def sel_begin(self, pos: tuple) -> None:
        self._sel_frozen = None   # a fresh drag drops any pending selection
        # …and so does the prompt's, so only one selection is ever live:
        # "copy selected" is a single button and must never be ambiguous
        # about which of the two panes it copies (R135b).
        self.input.buffer.exit_selection()
        self._sel_anchor, self._sel = self._unpad(pos), None
        self.app.invalidate()

    def sel_drag(self, pos: tuple):
        if self._sel_anchor is None:
            return NotImplemented
        pos = self._unpad(pos)
        self._sel = (min(self._sel_anchor, pos), max(self._sel_anchor, pos))
        self.app.invalidate()
        return None

    def sel_finish(self) -> bool:
        """MOUSE_UP: freeze the dragged range — stays highlighted and offers
        "copy selected" on the status bar until tapped (or a new drag starts).
        True = a drag happened (the caller swallows the click); False = it
        was a plain click."""
        sel, self._sel_anchor, self._sel = self._sel, None, None
        if sel is None or sel[0] == sel[1]:
            self.app.invalidate()
            return False
        text = self._sel_text(sel)
        if text.strip():
            self._sel_frozen = sel
            self._chat_click = None      # a drag is not half a double-click
            self._auto_copy(text)        # copy by default; /copy can override
        self.app.invalidate()
        return True

    def _auto_copy(self, text: str) -> None:
        """Copy a just-made chat selection to the clipboard and say so on the
        status bar. The "copy selected" button / `/copy` menu still work and,
        being a later copy, override what this put on the clipboard."""
        from . import clipboard
        try:
            how = clipboard.copy(text)
        except Exception as e:   # a copy failure must never break the mouse path
            self._sel_notice = (f"copy failed: {e}", time.monotonic())
            return
        self._sel_notice = (f"copied {len(text)} chars — {how}", time.monotonic())

    def chat_double_click(self, pos: tuple) -> bool:
        """Plain left MOUSE_UP in the chat: on the second click within
        `_DOUBLE_CLICK_S` on the same word, highlight that word and copy it.
        True = a word was selected (the caller swallows the click so a
        per-fragment handler, e.g. the thinking toggle, doesn't fire twice)."""
        now = time.monotonic()
        y, x = self._unpad(pos)
        last, self._chat_click = self._chat_click, (now, y, x)
        if (last is None or now - last[0] >= _DOUBLE_CLICK_S
                or last[1] != y or abs(last[2] - x) > 2):
            return False
        lines = "".join(f[1] for f in self._fragments()).split("\n")
        if y >= len(lines):
            return False
        for m in re.finditer(r"\w+", lines[y]):
            if m.start() <= x < m.end():
                self._chat_click = None          # consumed — a 3rd click starts over
                self.input.buffer.exit_selection()
                self._sel_frozen = ((y, m.start()), (y, m.end()))
                self._auto_copy(m.group())
                self.app.invalidate()
                return True
        return False

    def _input_sel_text(self) -> str:
        """Text selected in the prompt (drag or double-click), "" if none.

        R135b: `cut_selection()` on the *document* returns the (new document,
        clipboard data) pair without touching the buffer — `Buffer.copy_selection`
        would drop the selection as a side effect, which would make the very
        act of rendering the "copy selected" button erase what it copies."""
        buf = self.input.buffer
        if buf.selection_state is None:
            return ""
        return buf.document.cut_selection()[1].text

    def _sel_text(self, sel: tuple) -> str:
        (y0, x0), (y1, x1) = sel
        lines = "".join(f[1] for f in self._fragments()).split("\n")
        y0, y1 = min(y0, len(lines) - 1), min(y1, len(lines) - 1)
        if y0 == y1:
            return lines[y0][x0:x1]
        return "\n".join([lines[y0][x0:]] + lines[y0 + 1:y1] + [lines[y1][:x1]])

    def _pad(self) -> int:
        """Blank rows prepended so a short transcript hugs the input line
        (bottom-anchored, terminal-style) instead of floating at the top of
        the pane — keeps a challenge adjacent to the text that raised it."""
        info = getattr(self._chat_win, "render_info", None)
        if info is None:
            return 0
        return max(0, info.window_height - self._nlines - 1)

    def _render_lines(self) -> list:
        """R289: the transcript as a list of lines (fragment lists, handlers
        kept), re-split only from the first changed line. What
        `FormattedTextControl.create_content` did from scratch on EVERY frame
        (~2.6 times per frame, counting preferred_height) — measured at 9.6k
        lines, 63ms/frame, ~60% of it `split_lines`."""
        frags = self._fragments()      # takes (and releases) self._lock
        with self._lock:
            L = self._split_line
            if L < len(self._lines) or (L == 0 and not self._lines):
                if L >= len(self._line_starts):
                    L = len(self._line_starts)
                fi, off = self._line_starts[L] if L < len(self._line_starts) \
                    else (0, 0)
                del self._lines[L:]
                del self._line_starts[L:]
                cur: list = []
                self._line_starts.append((fi, off))
                for i in range(fi, len(frags)):
                    f = frags[i]
                    text = f[1][off:] if i == fi else f[1]
                    base = off if i == fi else 0
                    pos = 0
                    while True:
                        nl = text.find("\n", pos)
                        if nl == -1:
                            if pos < len(text):
                                cur.append((f[0], text[pos:], *f[2:]))
                            break
                        if nl > pos:
                            cur.append((f[0], text[pos:nl], *f[2:]))
                        self._lines.append(cur)
                        cur = []
                        self._line_starts.append((i, base + nl + 1))
                        pos = nl + 1
                self._lines.append(cur)
            self._split_line = 1 << 62
            return self._lines

    def _render_fragments(self):
        """What the chat control actually renders: the cached fragments,
        top-padded to bottom-anchor short content, with the live selection
        overlaid in reverse video (cache untouched)."""
        frags = self._fragments()
        pad = self._pad()
        if pad:
            frags = [("", "\n" * pad)] + frags
        sel = self._sel or self._sel_frozen
        if sel is None:
            return frags
        # selections are stored unpadded (see _unpad) — shift back for render
        (y0, x0), (y1, x1) = sel
        return _overlay(frags, (y0 + pad, x0), (y1 + pad, x1))

    # ── scrolling ─────────────────────────────────────────────────────────
    def scroll_by(self, n: int) -> None:
        if self._follow:
            self._scroll_y = self._nlines
        self._scroll_y = max(0, min(self._scroll_y + n, self._nlines))
        self._follow = self._scroll_y >= self._nlines
        self.app.invalidate()

    def scroll_end(self) -> None:
        self._follow = True
        self.app.invalidate()

    def _cursor(self):
        # the Window keeps this point visible — anchoring it to the last line
        # gives follow-the-tail; anchoring to _scroll_y holds a scroll spot.
        # Offsets by the bottom-anchor padding (0 once the pane is full).
        return Point(0, self._pad()
                     + (self._nlines if self._follow else min(self._scroll_y, self._nlines)))

    def set_phase(self, phase: str) -> None:
        if phase != self._phase:
            self._phase = phase
            self.app.invalidate()

    def set_running_note(self, note: str) -> None:
        """R102: what the busy status line shows in place of the phase word
        while a shell command is actually executing. Without this, the
        status bar kept saying "thinking… Ns" for the whole duration of a
        run_command/wait_until call — on_request() sets phase "thinking"
        once per LLM request, and nothing re-labels it for the tool-
        execution window that follows a response with tool_calls, which is
        exactly when the model ISN'T thinking, it's waiting on a subprocess.
        `note` empty clears it, reverting to the normal phase word."""
        if note != self._running_note:
            self._running_note = note
            self.app.invalidate()

    def invalidate_status(self) -> None:
        try:
            self.app.invalidate()
        except Exception:
            pass

    # ── question mode (blocking asks from the worker thread) ─────────────
    def _await_answer(self, on_cancel):
        """Block for the worker's answer, but wake on a confirmed cancel.

        R252: `self._answers.get()` used to block outright. Every blocking
        ask in a turn — the API-key prompt `_provider_for(interactive=True)`
        raises on a first run, an approval gate, a secret challenge — is
        therefore deaf to `fe.cancel_event`, which is the ONLY thing Esc-Esc's
        "Cancel this?" sets. And while `self._busy` is True the Esc gesture
        offers cancel and nothing else, so with the worker parked here the
        app had no way out at all: cancel did nothing, quit was unreachable,
        and the user had to kill the process. Opening that confirm menu also
        HIDES the pending question (`_prompt()` returns [] while a menu is
        up), which is why the prompt nobody answered was invisible.

        `on_cancel()` supplies the answer a cancel means for THIS caller —
        the same idea R214 settled for EOF: the safe answer differs per
        prompt, and only the caller knows it."""
        while True:
            try:
                return self._answers.get(timeout=_CANCEL_POLL_S)
            except queue.Empty:
                if self.fe.cancel_event.is_set():
                    return on_cancel()

    def _drop_stale_answers(self) -> None:
        """R657: a second Enter, digit, click or Esc lands before the worker
        has closed the menu and puts a second answer in the queue; the NEXT
        question (an approval, say) then took it as its own. Caller holds the
        input line, so whatever is queued now answers nothing on screen."""
        while True:
            try:
                self._answers.get_nowait()
            except queue.Empty:
                return

    def ask(self, prompt: str = "", secret: bool = False) -> str:
        # The UI (event-loop) thread is the one that DELIVERS answers, so an
        # ask() from it (e.g. via the builtins.input monkeypatch) can never
        # be answered — it deadlocks silently. Fail loudly instead. Any other
        # thread is fine: the worker calls engine.send() directly (R96f — no
        # nested per-turn thread in the TUI), so a mid-turn key prompt
        # arrives from the worker thread itself.
        if (self._ui_thread is not None
                and threading.current_thread() is self._ui_thread):
            raise RuntimeError(
                "ask()/input() called from the TUI event-loop thread — this "
                "would deadlock; route it through the session worker")
        # R253: everything from here down is inside the try, so that a raise
        # while CLAIMING the input line (a buffer/render call, not just the
        # wait below) can't leak the lock — a leaked `_prompt_lock` would
        # deadlock the worker thread on its next prompt, permanently.
        self._acquire_input_line()        # released in the finally
        try:
            # the question is NOT printed into the chat — it becomes the input
            # line's prompt, so the cursor sits right after it; the answered
            # pair is echoed into the transcript by the enter handler
            q = prompt or "?"
            if not q.endswith((" ", "\n")):
                q += " "
            # preserve any draft the user was typing before the challenge took
            # over the input line; restore it after the challenge is answered
            self._drop_stale_answers()
            self._saved_draft = self.input.document.text or self._take_menu_draft()
            self._question, self._secret = q, secret
            self.input.buffer.reset()
            self.app.invalidate()
            # R252: "" is what an unanswered prompt already means everywhere
            # this is reached from — `_prompt_and_store_key` reports "skipped",
            # `confirm`-style callers fall through to their default.
            return self._await_answer(lambda: "")
        finally:
            # R253: the release is its own nested finally, so a raise while
            # RESTORING (the buffer writes, the render) can't skip it either.
            # Ordering matters the other way too — the restore is state this
            # very lock protects, so it happens before the handoff.
            try:
                self._question, self._secret = None, False
                # restore the draft the user was typing before the challenge
                # took over the input line; assign .text directly to avoid the
                # async completer that insert_text() would trigger. R170d: the
                # .text setter only clamps cursor_position if it now exceeds
                # the new text's length — it never MOVES it, so it stayed
                # wherever buffer.reset() left it (0) instead of where the user
                # was actually typing. Put it back at the end, same place
                # Enter/normal typing would leave it.
                self.input.buffer.text = self._saved_draft
                self.input.buffer.cursor_position = len(self._saved_draft)
                self._saved_draft = ""
                self.app.invalidate()
            finally:
                self._prompt_lock.release()

    def _take_menu_draft(self) -> str:
        """R697: the draft a UI confirm (`_open_ui_menu`) is holding. A question
        that takes the input line over owns it from here, so the confirm can
        neither lose it nor put it into the question's answer."""
        draft, self._menu_draft = getattr(self, "_menu_draft", ""), ""
        return draft

    def _acquire_input_line(self) -> None:
        """R253: take the single-slot input line (see `_prompt_lock`).

        Blocks for the main worker — a turn's approval gate has to wait for
        whatever owns the line, and the owner is always something a human is
        actively looking at, so the wait is bounded by them answering it.
        Raises for a thread that marked itself `_prompt_nowait`, which is the
        side worker: parking it there would defeat the point of a channel
        that exists so a question never has to wait."""
        blocking = not getattr(self._prompt_nowait, "on", False)
        if not self._prompt_lock.acquire(blocking=blocking):
            raise InputLineBusy(
                "the running turn is using the input line")

    def select_menu(self, prompt: str, options: list[tuple[str, str]],
                    default_index: int | None = None,
                    eof_key: str | None = None) -> str | None:
        """Arrow-key menu, rendered in place of the input prompt (see `ask`
        for the same blocking-from-worker-thread contract). `default_index`
        only sets which row starts highlighted (e.g. the current model in
        `/model`) — Enter always requires the user to actually press it on
        that row, so this carries none of the classic REPL's blank-Enter
        safety concern (see `ui.select`). Returns `None` if the menu was
        explicitly dismissed instead of picked (e.g. a second click on the
        status bar's model name while the `/model` menu is open) — callers
        that care must treat `None` as "no change", same spirit as the
        classic REPL's blank-Enter-keeps-current behavior. R218: `run()`
        aliases `ui.select` to this method, so any keyword `ui.select`
        accepts must be accepted here too — `eof_key` (R214) is what a
        dismissal answers instead of `None` when the caller named a safe
        default (an approval gate that can't tell None from deny/approve);
        omit it and dismissal still returns `None`, unchanged."""
        if (self._ui_thread is not None
                and threading.current_thread() is self._ui_thread):
            raise RuntimeError(
                "select_menu() called from the TUI event-loop thread — this "
                "would deadlock; route it through the session worker")
        # R142a: an Esc-Esc confirm (`_open_ui_menu`) may already own the one
        # menu slot, and the two resolve by DIFFERENT routes — `_resolve_menu`
        # checks `_menu_on_select` first. Overwriting the prompt/options
        # without clearing that callback delivers THIS menu's answer to the
        # Esc confirm's resolver, so nothing ever reaches `_answers` and the
        # worker blocks forever mid-turn. Dropping the unanswered confirm
        # loses a question the user can simply ask again; keeping it loses
        # the session.
        # R251: never open a menu with nothing in it — arrows (`% len`) and
        # Enter (`options[index]`) both fail on an empty list, leaving a menu
        # on screen that no key can resolve while this call blocks the worker
        # thread on `_answers.get()` forever. Callers own the empty case
        # (`ui._pick_model` reports it); this is the structural backstop.
        if not options:
            return eof_key
        # R253: the claim and the whole setup share one try, so a raise while
        # opening the menu can't leak the lock — see `ask()` for why a leaked
        # `_prompt_lock` is permanent.
        self._acquire_input_line()        # released in the finally
        try:
            if self._menu_on_select is not None:
                self._menu_on_select = None
                self.append(dim("· pending confirm dismissed — answer this first\n"))
            self._drop_stale_answers()
            self._menu_prompt, self._menu_options = prompt, options
            self._menu_index = default_index or 0
            if hasattr(self, "input"):    # a stale draft must not bleed under the menu
                self._saved_draft = self.input.document.text or self._take_menu_draft()
                self.input.buffer.reset()
            self.app.invalidate()
            # R252: a cancel confirmed earlier in this same turn must not
            # leave the NEXT menu of the turn (an approval gate reached
            # before `run_turn` next polls `cancelled()`) blocking with no
            # way to answer it. `eof_key` is already the caller's stated safe
            # answer for "nobody is here to ask" (R214).
            answer = self._await_answer(lambda: eof_key)
            return eof_key if answer is None and eof_key is not None else answer
        finally:
            try:                          # R253 — see ask()'s finally
                self._menu_prompt = self._menu_options = None
                if hasattr(self, "input"):  # restore the draft being typed
                    self.input.buffer.text = self._saved_draft
                    # R170d: same fix as ask() — the .text setter doesn't move
                    # cursor_position to match, so it stayed at 0 from reset().
                    self.input.buffer.cursor_position = len(self._saved_draft)
                    self._saved_draft = ""
                self.app.invalidate()
            finally:
                self._prompt_lock.release()

    def update_menu_labels(self, prompt: str,
                           options: list[tuple[str, str]]) -> bool:
        """Swap the labels of the currently-open menu, keeping the highlighted
        row where it is, and repaint. Used by `/model`'s background price
        refresh (`_pick_model`): the fetch lands a second or two after the
        menu is already on screen, and the whole point is that the user sees
        the fresh price without reopening the picker.

        Guarded on prompt AND option count/keys matching, because the callback
        arrives from a network thread that has no idea what happened
        meanwhile: the user may have already picked a model and be sitting in
        an approval menu instead, and silently overwriting THAT menu's rows
        with model names would be a genuinely dangerous mislabel. Returns
        whether the repaint happened. Only the rows' display text changes;
        `_resolve_menu` keeps mapping the index onto the same key it did
        before, so an Enter in flight can't land on a different answer."""
        if not self._menu_options or self._menu_prompt != prompt:
            return False
        if [k for k, _ in options] != [k for k, _ in self._menu_options]:
            return False
        self._menu_options = options
        self.app.invalidate()
        return True

    def _menu_fragments(self):
        """The select() menu as formatted-text fragments for its own Window —
        each option on its own line, the pointer on the current index. Rendered
        as a real multi-line control (NOT the input prompt, whose BeforeInput
        processor turns embedded newlines into literal ^J).

        A label may itself carry raw ANSI colour codes (e.g. /model's [$]/
        [free] tags, built with the same GREEN/YELLOW constants the classic
        REPL prints directly) — parsed via ANSI(), not passed through as
        literal text, or those escapes would show as garbage characters
        instead of colour. Each parsed sub-fragment's own colour (if any) is
        layered ONTO the row's base style (selected/option) rather than
        replacing it, so a plain label (no escapes — the common case: approve/
        confirm menus) keeps exactly its old look."""
        try:
            if not self._menu_options:
                return []
            frags = [("class:menu.prompt",
                      (self._menu_prompt or "select") + "\n")]
            for i, (_, label) in enumerate(self._menu_options):
                selected = i == self._menu_index
                row_style = ("class:menu.selected" if selected
                             else "class:menu.option")
                click = self._menu_row_click(i)
                frags.append((row_style,
                              f" ❯ {i + 1}. " if selected else f"   {i + 1}. ",
                              click))
                for style, text, *_rest in ANSI(label).__pt_formatted_text__():
                    frags.append((f"{row_style} {style}".strip(), text, click))
                frags.append((row_style, "\n", click))
            frags.append(("class:menu.hint",
                          " ↑/↓ move · Enter/click select · number to jump"))
            return frags
        except Exception:
            return [("class:menu.prompt", "\n")]

    def _menu_height(self) -> int:
        # prompt + one row per option + hint row
        try:
            return (len(self._menu_options) + 2) if self._menu_options else 0
        except Exception:
            return 0

    def _menu_row_click(self, index: int):
        """Mouse handler for one `_menu_fragments()` row — click picks it
        outright rather than only moving the pointer, since a menu click
        already commits to a row the way Enter does (there's no hover-only
        state in a terminal). Works for BOTH menu paths (`select_menu()`'s
        blocking answers-queue and `_open_ui_menu()`'s callback) because
        both resolve through `_resolve_menu`, same as every other status-bar
        click handler already routes through it via Enter's key binding."""
        def handler(mouse_event):
            if mouse_event.event_type != MouseEventType.MOUSE_UP:
                return
            self._menu_index = index
            self._resolve_menu(index)
        return handler

    # R155: the four copy buttons ("session id", "copy last", "copy all",
    # "copy selected") became ONE "copy" button plus a picker. The status bar
    # is fixed-width and every feature that ships a copyable thing wanted
    # another button on it; a menu is the surface that doesn't run out of
    # room, and it gives each option a full phrase instead of an
    # eight-character label ("copy all" never said WHAT — it reads as the
    # visible chat, but the text comes from the session log, which since
    # R152's scrollback cap can hold more than the pane still shows).
    _COPY_LABELS = {
        # R256: "copy last" was ambiguous in the one way that mattered — it
        # takes the whole turn (prompt, thinking, every reply), and a user
        # who wanted just the answer had no row for it. Both are named now.
        "response": "copy last turn: answer only",
        "last": "copy last turn: prompt + replies",
        "turn": "copy last turn: everything",
        "session": "copy whole session",
        "id": "copy session id",
        "selected": "copy selected",
    }

    def _copy_menu_click(self):
        """Click handler for the status bar's "copy" button — opens the
        picker.

        `_open_ui_menu`, not `select_menu()`: a mouse handler runs on the UI
        event-loop thread, and `select_menu()` raises there by design (it
        blocks waiting for an answer only the UI thread can deliver — see
        `ask`). Same non-blocking, callback-delivered path the Esc-Esc
        confirms use.

        **The selection is captured HERE, before the menu opens.**
        `_open_ui_menu` resets the input buffer, which DESTROYS a prompt
        selection — so reading it in the resolver instead would make "copy
        selected" reliably copy nothing, the one option that can't survive
        being asked about. Precedence matches the old `_copy_selected`
        button: a prompt selection wins over a frozen chat one (only one can
        be live at a time, and the prompt's is the one with a visible
        cursor)."""
        def handler(mouse_event):
            if mouse_event.event_type != MouseEventType.MOUSE_UP:
                return
            # R697: a menu on screen may be one the worker is blocked on
            # (an approval); replacing it leaves that worker with no menu
            if self._menu_options is not None:
                return
            sel = self._input_sel_text()
            if not sel and self._sel_frozen is not None:
                sel = self._sel_text(self._sel_frozen)
            # `_open_ui_menu` resets the input buffer, which clears the TEXT
            # as well as the selection — so opening this menu would eat a
            # half-typed prompt. Only the SELECTION needs capturing here
            # (the resolver can no longer read it after reset); the draft
            # itself is now saved/restored generically by `_open_ui_menu`/
            # `_resolve_menu` (R171c) — this used to duplicate that with its
            # own `_copy_menu_draft`, which only ever became a no-op restore.
            self._copy_menu_sel = sel if sel.strip() else ""
            options = [("response", self._COPY_LABELS["response"]),
                       ("last", self._COPY_LABELS["last"]),
                       ("turn", self._COPY_LABELS["turn"]),
                       ("session", self._COPY_LABELS["session"]),
                       ("id", self._COPY_LABELS["id"])]
            if self._copy_menu_sel:
                options.append(("selected", self._COPY_LABELS["selected"]))
            # Esc is a no-op while a menu is open (R62 — the pick must be
            # explicit), so a mis-click needs a way out that isn't quitting
            # the menu system: an explicit row.
            options.append(("cancel", "cancel"))
            # a selection the user just made is almost certainly why they
            # clicked copy — start on it. Order stays fixed either way, so
            # the digit shortcuts never change meaning between clicks.
            default = len(options) - 2 if self._copy_menu_sel else 1
            self._open_ui_menu("copy:", options, self._resolve_copy_menu,
                               default_index=default)
        return handler

    def _resolve_copy_menu(self, key: str) -> None:
        """Perform the picked copy. Each branch keeps the threading behavior
        its own button already had (R155 is a UI consolidation, not a
        rethread): the bounded ones copy inline on the UI thread, and the
        whole-session one still goes through the worker inbox because its
        work is unbounded — see `_copy_all_chat`'s R129 note."""
        import time

        from . import clipboard
        sel, self._copy_menu_sel = self._copy_menu_sel, ""
        if key == "cancel":
            self.app.invalidate()
            return
        if key == "session":
            self.append(f"\n{CYAN}{BOLD}> {RESET}/copy all\n")
            self.scroll_end()
            self._route_submitted_line("/copy all")
            return
        if key == "selected":
            if not sel.strip():
                # the selection went away between click and pick (a redraw
                # dropped the frozen one) — say so rather than silently
                # copying nothing
                self._sel_notice = ("selection is gone", time.monotonic())
            else:
                how = clipboard.copy(sel)
                self._sel_notice = (f"copied {len(sel)} chars — {how}",
                                    time.monotonic())
            self._sel_frozen = None
            self.app.invalidate()
            return
        if key == "id":
            # same source the status bar itself used before R155
            # (ContextStats.session_id) rather than reaching into
            # engine.session — no new engine coupling for a moved button
            sid = str(self.engine.context_stats().session_id)
            how = clipboard.copy(sid)
            self._sel_notice = (f"session id copied — {how}", time.monotonic())
            self.app.invalidate()
            return
        if key == "response":
            # R256: bounded and engine-local, so it copies inline on the UI
            # thread like the other small rows — no inbox round trip.
            text = ui._outbound(self.engine.last_turn_final_reply())
            if not text:
                self._sel_notice = ("no reply in the last turn",
                                    time.monotonic())
            else:
                how = clipboard.copy(text)
                self._sel_notice = (f"final reply copied — {how}",
                                    time.monotonic())
            self.app.invalidate()
            return
        if key == "turn":
            text = ui._outbound(ui._raw_last_response_text(
                self.engine, self.fe, everything=True))
            if not text:
                self._sel_notice = ("nothing to copy yet", time.monotonic())
            else:
                how = clipboard.copy(text)
                self._sel_notice = (f"whole last turn copied — {how}",
                                    time.monotonic())
            self.app.invalidate()
            return
        # "last"
        text, label = ui._last_copyable_text(self.engine, self.fe)
        if not text:
            self._sel_notice = ("nothing to copy yet", time.monotonic())
        else:
            how = clipboard.copy(text)
            self._sel_notice = (f"{label} copied — {how}", time.monotonic())
        self.app.invalidate()

    def _short_model(self, model: str, local_model: str | None = None) -> str:
        """Status-bar name for a model: the vendor prefix dropped
        (`moonshotai/kimi-k2.7-code` → `kimi-k2.7-code`).

        R134g: line 1 holds identity (R56) and had grown to ~117 chars with a
        real model id — past 80 columns, where prompt_toolkit clips it and
        the rightmost links stop being clickable. The vendor prefix is the
        cheapest 11 characters in it: it never disambiguates anything on
        screen, and the full id is one click away in the picker.

        UNLESS it does disambiguate — two configured models sharing a short
        name keep their full ids, since a status bar that can't tell you
        which of them you're talking to is worse than a long one.

        The `local` sentinel is the one name that identifies nothing on its
        own, so it renders as `local: <loaded model>` when the live name is
        known (same vendor-prefix trim)."""
        if model == "local" and local_model:
            return f"local: {local_model.rsplit('/', 1)[-1]}"
        short = model.rsplit("/", 1)[-1]
        if short == model:
            return model
        others = [m.get("model", "") for m in getattr(self.engine, "models", [])
                  if m.get("model") != model]
        if any(o.rsplit("/", 1)[-1] == short for o in others):
            return model
        return short

    def _compactions_click(self):
        """Click handler for the status bar's `⤵N` compaction counter (R159)
        — asks whether to fold again, and runs `/compact` on yes.

        All three R155 traps apply, because this is a status-bar button that
        opens a menu:
        - `_open_ui_menu`, never `select_menu()`: a mouse handler runs on the
          UI event-loop thread, where `select_menu()` raises by design.
        - the draft is saved/restored generically by `_open_ui_menu`/
          `_resolve_menu` (R171c) — asking "compact again?" must never cost
          the user a half-written prompt, same as every other Esc-Esc/menu
          confirm now gets for free.
        - nothing is read in the resolver that the reset could have destroyed.

        The fold itself goes through the inbox, not this handler: compaction
        is a model request (`compact_history` calls `provider.turn`), so it
        belongs on the worker thread exactly like `/context` and `/copy-all`.
        """
        def handler(mouse_event):
            if mouse_event.event_type != MouseEventType.MOUSE_UP:
                return
            if not self._click_guard():
                return
            n = self.engine.compactions
            self._open_ui_menu(
                f"context folded {n}× this session — compact again?",
                [("y", "Yes — summarize older history and continue"),
                 ("n", "No")],
                self._resolve_compact_menu, default_index=1)
        return handler

    def _resolve_compact_menu(self, key: str) -> None:
        """The draft is already restored by `_resolve_menu` (R171c) before
        this callback runs — nothing left to do here but act on the pick."""
        if key == "y":
            self._route_submitted_line("/compact")

    def _undo_click(self):
        """Click handler for the status bar's `undo` button (feature request,
        2026-07-27) — reverts just the last mutation via `/undo`, not the
        whole tree.

        Routed through the inbox, NOT a status-bar confirm menu: a real
        incident showed a generic "undo the last mutation?" confirm (no file
        list — a mouse handler can't safely do the git plumbing `undo_preview`
        needs) let a click meant to undo one file (whose write landed OUTSIDE
        the checkpointed tree, `rewind.covers()`'s documented gap) silently
        revert a different, unrelated, already-sealed batch of real work
        instead — the confirm never named a single path, so there was nothing
        to catch it on. `ui._undo_cmd` (run on the worker thread, like
        `_cost_tree_click` routes `/context`) previews the affected paths and
        confirms against THOSE before touching anything."""
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP and self._click_guard():
                self.append(f"\n{CYAN}{BOLD}> {RESET}/undo\n")
                self.scroll_end()
                self._route_submitted_line("/undo")
        return handler

    def _cost_tree_click(self):
        """Click handler for the status bar's ctx gauge — the cost tree is
        that number broken down, so the gauge is the link (R135c; R134 spelled
        it out as its own " cost tree" label). Routed through the inbox, NOT run
        here: a mouse handler runs on the UI event-loop thread and this walks
        the whole session JSONL, which only grows (R20) — the exact shape
        R129 fixed for "copy all"."""
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP and self._click_guard():
                self.append(f"\n{CYAN}{BOLD}> {RESET}/context\n")
                self.scroll_end()
                self._route_submitted_line("/context")
        return handler

    def _cost_report_click(self):
        """Click handler for the status bar's `$` price (R168) — same
        machine-wide breakdown `/cost` prints, one tap away, same as tapping
        the ctx gauge is `/context`. Routed through the inbox for the same
        reason `_cost_tree_click` is: it reads every session log on the
        machine (R20's unbounded logs), not work for the UI thread."""
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP and self._click_guard():
                self.append(f"\n{CYAN}{BOLD}> {RESET}/cost\n")
                self.scroll_end()
                self._route_submitted_line("/cost")
        return handler

    def _route_submitted_line(self, line: str, force: bool = False) -> None:
        """R253: decide which of the two workers a submitted line goes to.

        Idle (the common case) — everything goes to `_inbox` exactly as
        before; this whole method is a no-op fork then. Busy is where it
        matters, and the fork is by what the line would TOUCH:

        - a read-only `/command` (`ui.side_safe_command`) → side channel,
          runs now;
        - `/model` with no sub-command → side channel, under the input-line
          lock, with the switch deferred to when the turn ends;
        - a plain prompt → side channel as a quick-ask (one provider call,
          no tools, not added to history — `Engine.quick_ask`);
        - anything else (`/clear`, `/compact`, `/rewind`, `/model add`, …)
          → main inbox, queued, WITH the reason said out loud.

        The last case is the point of the whole split: those genuinely have
        to wait, because they write the conversation the running turn owns.
        Before this, everything looked like that case."""
        if line.startswith("/ask ") and line[5:].strip():
            line = line[5:].strip() if not self._busy else line   # idle: just a prompt
        if not self._busy:
            self._inbox.put(line)
            return
        # R349: a bare "stop" typed mid-turn is a cancel, not a prompt. It used
        # to queue behind the running turn, so a looping turn never saw it.
        if line.strip().lower() in _STOP_WORDS:
            self.fe.cancel_event.set()
            self._side_cancel.set()
            self.append(dim("  (stopping — cancel requested)\n"))
            return
        if line.startswith("/"):
            cmd, _, arg = line[1:].partition(" ")
            if cmd.strip().lower() == "ask" and arg.strip():
                # R348: the old busy-prompt behaviour, now explicit
                self._note_if_side_busy()
                self._side_inbox.put(("ask", arg.strip()))
                return
            if ui.side_safe_command(line):
                self._note_if_side_busy()
                self._side_inbox.put(("cmd", line))
                return
            if cmd.strip().lower() == "model" and not arg.strip():
                self._note_if_side_busy()
                self._side_inbox.put(("model", line))
                return
            self.append(dim(f"  (queued — /{cmd.strip().lower()} changes the "
                            "session the running turn is using. Esc-Esc "
                            "cancels that turn.)\n"))
            self._inbox.put(line)
            return
        if line.startswith("!"):      # R697: a shell line, never a message for the model
            self._note_if_side_busy()
            self._side_inbox.put(("bash", line[1:]))
            return
        # R348: Ctrl+Enter (or Ctrl+Space) puts a mid-turn line straight into
        # the running turn — the model reads it with the next tool result.
        # Plain Enter queues it as the next prompt; `/ask <text>` is the side
        # question.
        if force:
            self.engine.add_steer(line)
            self.append(dim("  (injected — the model reads it with the next tool "
                            "result)\n"))
            return
        self._inbox.put(line)
        self._append_queued_hint(line)

    def _append_queued_hint(self, line: str) -> None:
        """R640: the "queued" note under a line, clickable to inject it."""
        with self._lock:
            self._chat.append({"kind": "queued", "line": line, "done": False})
            self._cache.append(None)
            self._line_counts.append(None)
            self._dirty(len(self._chat) - 1)
            self._evict_locked()
        self.app.invalidate()

    def _queued_click(self, entry: dict):
        def handler(mouse_event):
            if mouse_event.event_type != MouseEventType.MOUSE_UP:
                return NotImplemented
            if entry["done"]:
                return None
            moved = False
            if self._busy:
                with self._inbox.mutex:         # only this line, wherever it is in the queue
                    try:
                        self._inbox.queue.remove(entry["line"])
                        moved = True
                    except ValueError:
                        pass
            with self._lock:
                entry["done"] = True
                for i in range(len(self._chat) - 1, -1, -1):
                    if self._chat[i] is entry:
                        self._dirty(i)
                        break
            if moved:
                self.engine.add_steer(entry["line"])
                self.append_side(dim("  (injected — the model reads it with the next "
                                     "tool result)\n"))
            else:
                self.append_side(dim("  (nothing to inject — that line is no longer queued)\n"))
            self.app.invalidate()
            return None
        return handler

    # R253 removed `_note_if_busy()`. It printed one generic
    # "(queued — still running previous command)" for every line submitted
    # while busy, which is exactly the screenshot on the card: `/model` and
    # a plain prompt both reported as stuck with no reason and no recourse.
    # Most of those lines now don't queue at all, and the ones that still
    # must say WHY in `_route_submitted_line`.

    def _inject_queued(self) -> bool:
        """R351: Ctrl+Enter on an empty line makes whatever is queued behind
        the running turn enter NOW. Plain prompts are injected into the turn;
        side-safe `/commands` and `!` lines run on the side channel; a command
        that rewrites the session (`/clear`, `/compact`, …) cannot run beside
        the turn, so the turn is cancelled and the queue runs next, in order
        (plain prompts then wait their turn too: a cancel drops injections).
        Returns True if anything moved."""
        if not self._busy:
            return False
        lines = []
        while True:
            try:
                lines.append(self._inbox.get_nowait())
            except queue.Empty:
                break
        if not lines:
            return False

        def side(line):
            if line.startswith("!"):
                return ("bash", line[1:])
            if line.startswith("/"):
                cmd, _, arg = line[1:].partition(" ")
                if ui.side_safe_command(line):
                    return ("cmd", line)
                if cmd.strip().lower() == "model" and not arg.strip():
                    return ("model", line)
            return None

        must_wait = any(line.startswith("/") and side(line) is None for line in lines)
        keep, injected, ran = [], 0, 0
        for line in lines:
            target = side(line)
            if target is not None:
                self._note_if_side_busy()
                self._side_inbox.put(target)
                ran += 1
            elif must_wait or line.startswith("/"):
                keep.append(line)
            else:
                self.engine.add_steer(line)
                injected += 1
        for line in keep:
            self._inbox.put(line)
        if must_wait:
            self.fe.cancel_event.set()
            self.append(dim("  (cancelling the turn — the queued command changes "
                            "the session, so it runs next)\n"))
        elif injected:
            self.append(dim(f"  (injected {injected} queued prompt"
                            f"{'s' if injected > 1 else ''} — the model reads "
                            "them with the next tool result)\n"))
        return True

    def _note_if_side_busy(self) -> None:
        """The side channel's own "you're behind something" note (R245): a
        command submitted while another side-channel command is still
        running is draining behind it on `_side_inbox`, not lost — but
        silently so unless this says so."""
        if self._side_busy:
            self.append(dim("  (queued behind the other quick check)\n"))

    def _click_guard(self) -> bool:
        """Shared eligibility check for the line-2 hint buttons (/ commands,
        ! bash / > prompt, ? Help) — the input line must be free (empty, no
        challenge, no open menu, no exit-confirm, no open /nano editor) for
        a click to act. Valid in both prompt and bash mode — only the
        entering-bash-mode click additionally requires NOT already being in
        bash mode (see _enter_bash_mode_click). Also used as the `?` key
        binding's `filter=` (R110): with `self._editor is not None` making
        this False, the binding itself becomes ineligible and prompt_toolkit
        falls through to the focused editor's own default handling of `?`
        (a literal self-insert), instead of the handler running and
        stealing the keystroke via an in-body check."""
        return (self.input.document.text == "" and self._question is None
                and not self._secret and self._menu_options is None
                and not self._exit_confirm and self._editor is None)

    def _input_mouse_handler(self, inner):
        """Wraps the prompt's BufferControl handler so a double-click selects
        the WHOLE draft instead of prompt_toolkit's default word-under-cursor
        (R135a). A prompt draft is one thought you retype or copy wholesale,
        not prose you edit word by word — and word-select is still reachable
        by dragging.

        Wrapping rather than subclassing BufferControl: TextArea builds its
        own control internally, so there is no constructor to hook.

        `inner` gets every other event untouched, including the MOUSE_DOWNs of
        the double-click itself — those only move the cursor and drop the
        selection, which we redo here.

        R135f (review pass): two bugs found after R135b shipped.
        - A plain click-drag *inside* the prompt never went through the
          double-click branch below, so it never cleared a frozen CHAT
          selection — "only one selection is ever live" held for the
          double-click gesture but not a drag, leaving `_sel_frozen` and a
          fresh prompt selection lit up at once. Every MOUSE_DOWN here now
          drops it, mirroring `sel_begin()`'s clear for the chat side.
        - `_input_click_at` used to record `now` on every qualifying
          MOUSE_UP, including the one that just fired a double-click. A
          third click shortly after (meant to place the cursor) then saw
          itself as paired with THAT click and re-selected the whole draft
          instead. The fired click's timestamp is now consumed (reset to
          0.0) so it can't pair again."""
        def handler(mouse_event):
            if (mouse_event.event_type == MouseEventType.MOUSE_DOWN
                    and mouse_event.button == MouseButton.LEFT):
                self._sel_frozen = None
            if (mouse_event.event_type == MouseEventType.MOUSE_UP
                    and mouse_event.button == MouseButton.LEFT):
                now = time.monotonic()
                last, self._input_click_at = self._input_click_at, now
                buf = self.input.buffer
                # focus check: the click that focuses the prompt must not also
                # count as half a double-click on whatever was focused before
                if (now - last < _DOUBLE_CLICK_S and buf.text
                        and self.app.layout.current_control is self.input.control):
                    self._sel_frozen = None   # see _copy_selected
                    self._input_click_at = 0.0   # consumed — see docstring
                    buf.exit_selection()
                    buf.cursor_position = 0
                    buf.start_selection()
                    buf.cursor_position = len(buf.text)
                    self.app.invalidate()
                    return None
            return inner(mouse_event)
        return handler

    def _open_model_picker(self):
        """Click handler for the model name on the status bar — same as
        typing `/model` and hitting Enter: opens the model-selection menu.
        A second tap while that same menu is already open closes it instead
        (same "no change" outcome as a blank Enter in the classic REPL) —
        specifically the model picker, not just any open menu, so this click
        target only ever affects its own menu."""
        def handler(mouse_event):
            if mouse_event.event_type != MouseEventType.MOUSE_UP:
                return
            if self._menu_options is not None:
                if self._menu_prompt == "Select model":
                    self._answers.put(None)   # unblocks select_menu(); its
                    # own finally clears menu state + invalidates
                return
            if self._click_guard():
                self.append(f"\n{CYAN}{BOLD}> {RESET}/model\n")
                self.scroll_end()
                self._route_submitted_line("/model")
        return handler

    def _open_commands(self):
        """Click handler for the "/ commands" hint — toggle: with the
        autocomplete popup closed, opens it listing every command (no `/`
        inserted into the prompt — SlashCompleter lists all commands for an
        empty buffer, each completion carrying its own leading `/`); with
        the popup already open, a second tap closes it instead."""
        def handler(mouse_event):
            if mouse_event.event_type != MouseEventType.MOUSE_UP:
                return
            buf = self.input.buffer
            if buf.complete_state is not None:
                buf.cancel_completion()
                self.app.invalidate()
            elif self._click_guard():
                self.app.layout.focus(self.input)
                buf.start_completion()
                self.app.invalidate()
        return handler

    def _insert_newline_click(self):
        """Click handler for the "\\n/\\br newline" and "Ctrl+J newline"
        hints — inserts a real newline into the prompt, same as Ctrl+J."""
        def handler(mouse_event):
            if (mouse_event.event_type == MouseEventType.MOUSE_UP
                    and self._question is None and not self._secret
                    and self._menu_options is None
                    and not self._exit_confirm):
                self.app.layout.focus(self.input)
                self.input.buffer.insert_text("\n")
                self.app.invalidate()
        return handler

    @staticmethod
    def _bash_cd_target(cmd: str) -> str | None:
        """If `cmd` is a plain `cd` / `cd <path>` (no `&&`, `;`, `|`, etc.
        chaining it with anything else), return the target path (`~` when
        bare). Returns None for anything else, so those fall through to a
        normal subprocess run.

        Bug fix: this used to `shlex.split(cmd)` and refuse anything past
        2 tokens — meaning `cd Delete Latter` (a real, unquoted folder name
        with a space, e.g. inserted verbatim by Tab-completion's
        PathCompleter, which does not escape spaces) was rejected as
        "ambiguous" and fell through to `subprocess.run`, which mangled it
        into `cd: Delete: No such file or directory` (sh treats the second
        word as a second, ignored argument). `cd` only ever takes ONE path
        argument in any shell, so there is no real ambiguity to preserve:
        everything after `cd ` is now taken as the literal target,
        stripping a single layer of straight quotes if the whole remainder
        is quoted (so `cd "some dir"`/`cd 'some dir'`, typed the
        traditionally-quoted way, still resolves to `some dir` and not the
        literal quote characters)."""
        if any(op in cmd.strip() for op in ("&", ";", "|", "<", ">", "\n")):    # R658: any of these is for bash
            return None
        stripped = cmd.strip()
        if stripped != "cd" and not stripped.startswith("cd "):
            return None
        rest = stripped[2:].strip()
        if not rest:
            return "~"
        if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in "\"'":
            return rest[1:-1]
        return rest

    def _enter_bash_mode_click(self):
        """Click handler for the "! bash" hint — same as typing `!` on an
        empty prompt: enters persistent bash mode."""
        def handler(mouse_event):
            if (mouse_event.event_type == MouseEventType.MOUSE_UP
                    and not self._bash_mode and self._click_guard()):
                self._bash_mode = True
                self.app.layout.focus(self.input)
                self.app.invalidate()
        return handler

    def _leave_bash_mode_click(self):
        """Click handler for the "> prompt" hint shown while in bash mode —
        leaves bash mode and returns to the normal prompt (clears any typed
        shell command, same as the Esc-Esc "Leave bash mode?" -> Yes path,
        but as a single explicit tap)."""
        def handler(mouse_event):
            if (mouse_event.event_type == MouseEventType.MOUSE_UP and self._bash_mode
                    and self._question is None and not self._secret
                    and self._menu_options is None and not self._exit_confirm):
                self._bash_mode = False
                self.input.buffer.reset()
                self.app.layout.focus(self.input)
                self.app.invalidate()
        return handler

    # ── /nano — built-in text editor (R110) ────────────────────────────────
    def open_nano(self, path: Path, check_busy: bool = True) -> None:
        """Open `path` in the editor: chat area (section 1) shows the file,
        the input line (section 2) hides, and the status bar swaps to
        save/close buttons (section 3, "type 2"). Refuses (with a short
        message, same wording either way) on a bad extension, a missing
        file (never auto-created), a file over 1MB, an already-open editor
        (defensive — both entry points, `/nano` and a bash-output filename
        click, live in areas that are themselves hidden while `self._editor`
        is set, so this shouldn't be reachable in practice; it's cheap
        insurance against a future second call path silently discarding
        unsaved edits), or a read failure (permissions, or a file that
        matches the extension allowlist but isn't valid UTF-8) — no
        exception ever reaches the caller, since this can run on the UI
        thread directly (a filename click) with nothing above it to catch
        one. `path` must already be resolved by the caller: `/nano <file>`
        leaves relative paths to Python's normal cwd-relative resolution; a
        filename clicked in bash-mode output is joined against the tracked
        `_bash_cwd` (R107) before calling this.

        May run on the worker thread (`/nano` reaches here via
        `_handle_command`) or the UI thread (a filename click's mouse
        handler) — `layout.focus()` is dispatched through
        `call_soon_threadsafe` when called off the UI thread, matching the
        one other cross-thread UI call in this file (`/quit`'s
        `app.exit()`); unlike `select_menu()`'s plain flag mutation, a focus
        change touches the Layout's internal control stack and has no
        established thread-safety contract of its own.

        Refuses outright while a menu/question/secret challenge is active,
        OR while the worker is busy with something ELSE (bug found on
        review): a bash-output filename click is reachable from the mouse
        at ANY time — the chat pane's own visibility isn't gated on
        `self._menu_options`/`self._busy`, only on `self._editor`/help —
        so clicking a filename while e.g. `/model`'s picker is open used
        to open the editor right on top of it. `self._editor is not None`
        then made every key the menu needs — Enter, arrows, digits — is
        ineligible via `filter=_no_editor`, so the menu became permanently
        unresolvable and the worker thread, still blocked on
        `select_menu()`'s `self._answers.get()`, deadlocked for the rest
        of the session. The `self._busy` check closes a narrower version
        of the same race: a background LLM turn/bash command with no
        menu/question active YET can still reach one moments later (e.g.
        a tool-call approval gate) — `self._busy` stays True for a line's
        entire processing, menu/question included, so it's a strictly
        broader and simpler signal than enumerating every individual
        blocking state.

        `check_busy=False` for `/nano` itself (bug fix): the worker sets
        `self._busy = True` for a line BEFORE dispatching it, so `/nano`
        landing here via `_handle_command` always found itself "busy" —
        self-blocking on every call, `/nano <file>` could never open
        anything. The `_busy` guard only protects the OTHER entry point
        (a mouse click on the UI thread racing a DIFFERENT command already
        running on the worker thread) — `/nano`'s own synchronous call
        can't race itself, so it skips the check."""
        if self._editor is not None:
            print(f"nano: already editing {self._editor['path']} "
                  "— close it first")
            return
        if ((check_busy and self._busy) or self._menu_options is not None
                or self._question is not None or self._secret):
            print("nano: busy — try again once the current command/turn finishes")
            return
        # R150b: help and the editor both live in the chat area but their
        # visibility filters are independent, so `?` then `/nano <file>` drew
        # BOTH, splitting the screen — and help was then undismissable,
        # because `?` and the help click target both require
        # `self._editor is None` (via `_click_guard`) while Escape is
        # `filter=_no_editor`. Help is a transient overlay, not a challenge
        # that must be answered, so opening a file just closes it.
        self._help_visible = False
        if path.suffix.lower() not in _NANO_EXTS:
            print(f"nano: unsupported file type: {path.suffix or '(none)'}")
            return
        if not path.is_file():
            print(f"nano: no such file: {path}")
            return
        try:
            if path.stat().st_size > _NANO_MAX_BYTES:
                print(f"nano: file too large (> {_NANO_MAX_BYTES // 1_000_000}MB): {path}")
                return
            text, crlf = tools._read_for_edit(path)      # R697: a CRLF file stays CRLF
        except (OSError, UnicodeDecodeError) as e:
            print(f"nano: can't open {path}: {e}")
            return
        self._editor = {"path": path, "original": text, "crlf": crlf}
        self._editor_area.buffer.document = Document(text, 0)
        self._nano_dirty_cache = False        # just loaded — known clean
        if self._ui_thread is not None and threading.current_thread() is not self._ui_thread:
            self.app.loop.call_soon_threadsafe(
                lambda: self.app.layout.focus(self._editor_area))
        else:
            self.app.layout.focus(self._editor_area)
        self.app.invalidate()

    def _nano_dirty(self) -> bool:
        if self._editor is None:
            return False
        if self._nano_dirty_cache is None:
            self._nano_dirty_cache = (
                self._editor_area.buffer.text != self._editor["original"])
        return self._nano_dirty_cache

    def _nano_save(self) -> bool:
        """Best-effort — a write failure (disk full, permissions, the
        parent directory disappeared mid-edit) is reported the same way an
        open failure is, and leaves `dirty` alone (still True) so the
        toolbar keeps offering save rather than silently pretending it
        succeeded. Returns whether it actually wrote, so "save and close"
        can refuse to discard the buffer on a failed save."""
        text = self._editor_area.buffer.text
        try:
            # R249: the same atomic, mode- and symlink-preserving write R241
            # gave `write_file`/`edit_file`/`apply_patch`. `/nano` edits the
            # SAME class of file those tools do — the user's own config.yaml,
            # a shell script, a doc — so a plain `write_text` here leaves it
            # truncated on a crash/ENOSPC exactly as it did there, and swaps
            # an edited symlink for a regular file. R241 hardened the model's
            # three write paths and missed the human's one.
            write_text_preserving(self._editor["path"], tools._restore_newlines(
                text, self._editor.get("crlf", False)))
        except OSError as e:
            print(f"nano: can't save {self._editor['path']}: {e}")
            return False
        self._editor["original"] = text
        self._nano_dirty_cache = False         # just saved — known clean
        self._nano_close_confirm = False
        return True

    def _nano_close(self) -> None:
        self._editor = None
        self._nano_dirty_cache = None
        self._nano_close_confirm = False
        self._editor_area.buffer.reset()
        self.app.layout.focus(self.input)

    def _nano_save_click(self):
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP and self._editor is not None:
                self._nano_save()
                self.app.invalidate()
        return handler

    def _nano_close_click(self):
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP and self._editor is not None:
                # R125c: dirty + first click arms the confirm instead of
                # discarding immediately — a second click (label now reads
                # "discard changes?") is what actually closes.
                if self._nano_dirty() and not self._nano_close_confirm:
                    self._nano_close_confirm = True
                else:
                    self._nano_close()
                self.app.invalidate()
        return handler

    def _nano_save_close_click(self):
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP and self._editor is not None:
                if self._nano_save():        # don't discard on a failed write
                    self._nano_close()
                self.app.invalidate()
        return handler

    def _nano_scroll(self, page_up: bool) -> None:
        """Page the editor content, click-only (no key binding — R110's
        editor has none by design). Reuses prompt_toolkit's own
        scroll_page_up/scroll_page_down rather than reimplementing page
        math: both only read `event.app`, so a minimal stand-in with just
        that attribute is enough. Requires the editor's Window to have
        rendered at least once (`render_info` — unset before the first
        real draw); with no real terminal/render loop, this is a no-op,
        same as prompt_toolkit's own default PageUp/PageDown binding would
        be in that situation.

        Forces an immediate synchronous redraw (`app._redraw()`) after
        scrolling, not just `app.invalidate()` — confirmed bug otherwise:
        `scroll_page_up`/`down` compute against `Window.render_info`, which
        only updates on an actual render pass. `invalidate()` merely
        SCHEDULES one for whenever the event loop next gets to it, so
        clicking faster than a redraw can keep up (very much how someone
        actually clicks "page up" repeatedly to reach the top of a long
        file quickly) made every click after the first compute against the
        SAME stale render_info — each one only nudged the cursor up by a
        single line instead of a full page, so reaching the top took
        dozens of clicks instead of a handful. `_redraw()` is documented
        "not thread safe — from other threads use invalidate()"; safe here
        since mouse-click handlers already run on the UI/event-loop
        thread."""
        from prompt_toolkit.key_binding.bindings import scroll as pt_scroll
        event = type("_Event", (), {"app": self.app})()
        (pt_scroll.scroll_page_up if page_up else pt_scroll.scroll_page_down)(event)
        self.app._redraw()

    def _nano_wheel_scroll(self, up: bool) -> None:
        """Mouse-wheel scroll over the editor — installed over Window's own
        default `_scroll_up`/`_scroll_down` (see `_build_app`), which turned
        out to be broken for exactly the kind of file this feature is for:
        prose with long lines that wrap (confirmed against this repo's own
        ARCHITECTURE.md, 260-char lines at 80 columns). Window's default
        wheel-scroll decides whether to move the cursor along with the view
        via a screen-position heuristic (`cursor_position.y >= window_height
        - 1 - offset`) that prompt_toolkit's own source admits is incomplete
        for wrapped lines ("TODO: not entirely correct yet in case of line
        wrapping and long lines" — `layout/containers.py`'s `_scroll_up`).
        When that heuristic fails to track the cursor upward, the cursor
        falls behind the view, and the very next render's "keep the cursor
        visible" pass (which runs on every render, unconditionally) drags
        the view back down toward it — fighting every subsequent scroll-up
        tick in real time. Confirmed: 400 ticks of the DEFAULT scroll_up
        (even with a forced redraw after each one, ruling out the separate
        stale-render_info issue R110 already fixed for the page buttons)
        only netted 57 lines of net upward movement on ARCHITECTURE.md —
        scrolling down worked fully, scrolling up got stuck partway.
        (`scroll_page_up`/`scroll_page_down`, reused for the page up/down
        buttons, don't have this problem — they derive the target line from
        `render_info.first_visible_line()`/`last_visible_line()`, which
        already correctly translates through wrapping.)

        Fixed the same way: instead of nudging `vertical_scroll` directly
        and hoping the cursor follows, move the CURSOR to just past the
        current edge (via the same wrap-aware `first_visible_line()`/
        `last_visible_line()` translation) and let the proven-correct
        "keep cursor visible" auto-scroll bring the view along — the same
        mechanism `scroll_page_up`/`down` already rely on successfully.
        Confirmed fixed: the same 400+400 ticks now correctly reach
        `vertical_scroll == 0`, not partway."""
        w = self._editor_area.window
        buf = self._editor_area.buffer
        info = w.render_info
        if info is None:
            return
        if up:
            target = max(0, info.first_visible_line() - _NANO_WHEEL_LINES)
        else:
            target = min(buf.document.line_count - 1,
                         info.last_visible_line() + _NANO_WHEEL_LINES)
        buf.cursor_position = buf.document.translate_row_col_to_index(target, 0)
        self.app._redraw()

    def _nano_page_up_click(self):
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP and self._editor is not None:
                self._nano_scroll(page_up=True)   # already redraws synchronously
        return handler

    def _nano_page_down_click(self):
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP and self._editor is not None:
                self._nano_scroll(page_up=False)  # already redraws synchronously
        return handler

    def _nano_status_fragments(self):
        """The "type 2" toolbar (R110): actions on line 1 — "close" (clean)
        or "save"/"save and close" (dirty) first, then "page up"/"page
        down" always last (scrolling isn't gated on dirty) — each styled
        `class:status.id` (underlined, same as every other clickable
        status-bar link) so they read as tappable; file identity (bare
        filename, no path — line 2) on line 2, deliberately NOT underlined
        since it isn't a click target."""
        line1 = [("class:status", " ")]
        if self._nano_dirty():
            line1 += [("class:status.id", "save", self._nano_save_click()),
                      ("class:status", " · "),
                      ("class:status.id", "save and close",
                       self._nano_save_close_click()),
                      ("class:status", " · ")]
        close_label = ("discard changes?" if self._nano_close_confirm
                      else "close")
        line1 += [("class:status.id", close_label, self._nano_close_click()),
                  ("class:status", " · "),
                  ("class:status.id", "page up", self._nano_page_up_click()),
                  ("class:status", " · "),
                  ("class:status.id", "page down", self._nano_page_down_click())]

        path = self._editor["path"]
        doc = self._editor_area.buffer.document
        pos = f" — line {doc.cursor_position_row + 1}/{doc.line_count}"
        dirty_mark = " [modified]" if self._nano_dirty() else ""
        frags = list(line1)
        # R137: same blank-row gap as the normal status bar, now that the
        # window is 3 rows — leaving this at a bare "\n" would show as a
        # dangling empty row instead of it reading as the normal bar's
        # rhythm continuing while /nano is open.
        frags.append(("", "\n\n"))
        frags.append(("class:status", f" {path.name}{pos}{dirty_mark}"))
        return frags

    def _dismiss_notice_click(self):
        """Click handler for the "✂ {msg}" copy-notice on line 2 — dismisses
        it immediately instead of waiting out its 4s timer, so line 2 drops
        straight back to the key-hint row."""
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP:
                self._sel_notice = ("", 0.0)
                self.app.invalidate()
        return handler

    def _toggle_help_click(self):
        """Click handler for the "? Help" hint — same as pressing `?` on an
        empty prompt: opens/closes the help overlay."""
        def handler(mouse_event):
            if mouse_event.event_type == MouseEventType.MOUSE_UP and self._click_guard():
                self._help_visible = not self._help_visible
                if not self._help_visible:
                    self.app.layout.focus(self.input)
                self.app.invalidate()
        return handler

    def _resolve_menu(self, index: int) -> None:
        # R251: a click/digit/Enter can arrive after the menu closed (a stale
        # mouse handler holds its own index), and an empty or shorter list
        # then raises inside a key binding rather than doing nothing.
        if not self._menu_options or not 0 <= index < len(self._menu_options):
            return
        key, label = self._menu_options[index]
        self.append(f"{self._menu_prompt}\n  → {label}\n")
        if self._menu_on_select is not None:
            # opened via _open_ui_menu (a UI-thread confirm, e.g. Esc-Esc
            # quit/leave-bash) — resolve by calling back directly, NOT the
            # answers queue: nothing is blocked on select_menu() waiting for
            # it (the opener IS the UI thread, so it couldn't have blocked).
            cb = self._menu_on_select
            self._menu_prompt = self._menu_options = self._menu_on_select = None
            draft, self._menu_draft = getattr(self, "_menu_draft", ""), ""
            if draft and hasattr(self, "input") and not self.input.buffer.text:
                self.input.buffer.text = draft
                self.input.buffer.cursor_position = len(draft)
            self.app.invalidate()
            cb(key)
        else:
            self._answers.put(key)

    def _open_ui_menu(self, prompt: str, options: list[tuple[str, str]],
                      on_select, default_index: int = 0) -> None:
        """Non-blocking arrow-key menu for a confirmation triggered directly
        by a key binding (Esc-Esc quit / Esc-Esc leave bash mode) — the UI
        thread itself is the opener, so it can't use the worker-thread-
        blocking `select_menu()` (that would deadlock waiting on its own
        answer, same reason `ask()`/`select_menu()` raise if called from the
        UI thread). Reuses the identical rendering/nav (`_menu_fragments`,
        arrow keys, digit jump — Esc is a no-op while open, the pick must be
        explicit) — only how the choice
        is DELIVERED differs (`on_select(key)` callback vs. the answers
        queue)."""
        if not options:
            return                      # R251: see select_menu
        self._menu_prompt, self._menu_options = prompt, options
        self._menu_index = default_index
        self._menu_on_select = on_select
        if hasattr(self, "input"):
            # R171: save whatever the user had typed BEFORE reset() clears
            # it. The Esc-Esc confirms (cancel/leave-bash/quit) all open
            # through here with no draft save of their own — the 2s arm
            # window lets the user type after arming, and the second Esc
            # used to eat that draft outright (same bug class as R150c/R155,
            # which only covered the copy menu and the compactions click).
            # Restored in `_resolve_menu` on every outcome, cancel included.
            self._menu_draft = self.input.buffer.text
            self.input.buffer.reset()
        self.app.invalidate()

    def _cancellable(self) -> bool:
        """Is there running work Esc-Esc can stop: the main worker (a turn or
        a `!` command) or a side question/command?"""
        return self._busy or self._side_kind in ("ask", "bash")

    def _resolve_bash_leave_menu(self, key: str) -> None:
        if key == "leave":
            self._bash_mode = False
            self.input.buffer.reset()
        self.app.invalidate()

    def _resolve_quit_menu(self, key: str, app_exit) -> None:
        if key == "yes":
            app_exit()

    def _resolve_cancel_menu(self, key: str, app_exit=None) -> None:
        if key == "cancel":
            if self._busy:      # R697: it ended meanwhile; a late set would cancel the NEXT line
                self.fe.cancel_event.set()
        elif key == "side":               # R254i — the side turn only
            self._side_cancel.set()
        elif key == "quit" and app_exit is not None:
            app_exit()

    def _typed_over_exit(self) -> None:
        """The user started typing while a quit question was pending — they
        have moved on, exactly as R62 treats an Esc that lands in a different
        state. Also un-freezes `_click_guard`, which gates `?`, `/ commands`
        and `! bash` on this same flag."""
        if self._exit_confirm:
            self._exit_confirm = False
            if self._esc_armed == "exit":
                self._esc_armed = None
            self.app.invalidate()

    def _on_escape(self, app_exit) -> None:
        """Esc, in priority order: close an open completion/confirm menu;
        leave bash mode; cancel the in-flight request; confirm/dismiss a
        pending exit question; clear typed text; on an idle empty prompt,
        offer to quit.

        THE GENERIC RULE: any state that needs confirmation (cancel busy
        work, leave bash mode, quit) uses the SAME double-Esc-within-2s
        gesture — one press arms + shows a status-bar hint, the second press
        opens an explicit arrow-key Yes/No question (`_open_ui_menu`) the
        user picks from, same as any other menu in the app. A press after
        the window (or while in a DIFFERENT state) is a fresh first press,
        never a stale leftover confirm from an earlier, different Esc.
        `app_exit` is called to quit (injected so this is callable/testable
        without a real Application)."""
        buf = self.input.buffer
        import time as _t
        now = _t.monotonic()

        def _armed(kind: str) -> bool:
            return self._esc_armed == kind and now - self._esc_armed_at < 2

        def _arm(kind: str) -> None:
            self._esc_armed, self._esc_armed_at = kind, now

        if self._menu_options is not None:
            if self._menu_prompt == "Select model":
                # the model picker alone allows a bare Esc to cancel — it's a
                # picker over the CURRENT model, not a challenge that must be
                # answered, so backing out with no change is a valid outcome.
                # Every other select()/confirm menu still requires an
                # explicit pick (see test_menu_esc_is_noop_while_open).
                self._answers.put(None)
            elif self._menu_prompt == "Quit Aurora?":
                # R261: reported lockup — a garbled prompt (leaked mouse
                # escape bytes) got mashed with repeated Esc to clear it,
                # which walked straight through THREE different Esc
                # meanings in one breath: clear-the-draft (1st), arm the
                # quit gesture (2nd, buffer now empty), open this menu
                # (3rd, still within the 2s window). From here every
                # further Esc used to be a no-op (the branch below, same
                # as any other confirm) — so mashing Esc to escape the
                # menu you didn't mean to open did nothing, and typing did
                # nothing either (R211 swallows it while a menu is up):
                # indistinguishable from the app being frozen. Unlike
                # leave-bash/cancel/copy, "don't quit" is never a
                # destructive outcome to default to, so this gets the same
                # bare-Esc-cancels exemption as "Select model" — resolved
                # through `_resolve_menu` (not the answers queue, this
                # menu was opened via `_open_ui_menu`'s callback style) so
                # the draft-restore and open-menu bookkeeping stay
                # identical to an explicit "No, stay" pick.
                self._resolve_menu(
                    next(i for i, (k, _) in enumerate(self._menu_options)
                        if k == "no"))
            # else: a challenge/confirm menu is open — require an explicit pick
        elif buf.complete_state:
            # R150d: this branch now sits where the docstring above always
            # said it did — BEFORE bash mode. Behind it, an Esc in bash mode
            # with `cd Doc<Tab>`'s PathCompleter popup open armed the
            # leave-bash gesture instead of dismissing the popup, and the
            # `elif buf.text` clear-the-draft branch was unreachable in bash
            # mode entirely. Closing an open popup is the narrower, more
            # local action, so it wins — same reasoning that puts the menu
            # check first.
            buf.cancel_completion()
        elif self._bash_mode and (buf.text or not self._cancellable()):
            if _armed("bash"):
                self._esc_armed = None
                self._open_ui_menu("Leave bash mode?", [
                    ("leave", "Yes — leave, back to the prompt"),
                    ("stay", "No — stay in bash mode"),
                ], self._resolve_bash_leave_menu)
            elif buf.text:
                # in bash mode too, a typed-but-unwanted command clears
                # first; the leave-bash gesture is for an EMPTY prompt
                buf.reset()
            else:
                _arm("bash")
        elif self._cancellable():
            # R452: in bash mode too: a running `!sleep 200` is cancelled by
            # the same Esc-Esc as a turn (it used to offer "Leave bash mode?")
            if _armed("cancel"):
                self._esc_armed = None
                rows = []
                if self._busy:
                    rows.append(("cancel", "Yes, cancel"))
                # R254i: the side channel is separately cancellable, and only
                # offered when something is actually on it — so the rows stay
                # exactly as they were whenever nothing is (the common case).
                # R257: `_side_cancel` is polled by `quick_ask` and by
                # nothing else, so offering this while the channel is running
                # a `!` command promised a stop that silently did nothing.
                # R452: a side `!` command now polls it too
                if self._side_kind == "ask":
                    rows.append(("side", "Cancel the side question"))
                elif self._side_kind == "bash":
                    rows.append(("side", "Cancel the side command"))
                rows.append(("continue", "No, keep going"))
                # R252: the ONLY exit offered while busy used to be
                # cancel, so a turn that cancel couldn't reach left no
                # way out of the app short of killing it.
                rows.append(("quit", "Quit Aurora"))
                self._open_ui_menu("Cancel this?", rows,
                    lambda key: self._resolve_cancel_menu(key, app_exit))
            else:
                _arm("cancel")
        elif self._exit_confirm:
            if _armed("exit"):
                self._exit_confirm = False
                self._esc_armed = None
                self._open_ui_menu("Quit Aurora?", [
                    ("yes", "Yes, quit"),
                    ("no", "No, stay"),
                ], lambda key: self._resolve_quit_menu(key, app_exit))
            else:
                _arm("exit")   # keeps _exit_confirm True, re-arms the window
        elif buf.text:
            buf.reset()
        elif self._question is None and not self._secret:
            self._exit_confirm = True
            _arm("exit")

    # ── layout ────────────────────────────────────────────────────────────
    def _build_app(self):
        self._chat_win = chat_win = Window(
            _ChatControl(self, text=self._render_fragments, focusable=False,
                         get_cursor_position=self._cursor, show_cursor=False),
            wrap_lines=True, style="class:chat")

        from prompt_toolkit.history import FileHistory
        # R452: one history per mode (see the `_bash_mode` setter)
        self._histories = {
            "prompt": FileHistory(str(aurora_home() / "input_history")),
            "bash": FileHistory(str(aurora_home() / "bash_history")),
        }
        def _prompt():
            # during a blocking ask, the challenge itself is the prompt —
            # the cursor lands right after "…[c]omment: " (no bottom-bar hop).
            # A select() menu is NOT here — it renders in its own window above
            # and the input line is collapsed to height 0. Same for /nano
            # (R110): the editor owns the chat area instead.
            if self._menu_options is not None or self._editor is not None:
                return []
            if self._question is not None:
                return ANSI(self._question).__pt_formatted_text__()
            if self._bash_mode:                  # `!` mode: $ instead of >
                return [("bold fg:ansigreen", "$ ")]
            return [("bold fg:ansicyan", "> ")]

        _ansi = re.compile(r"\x1b\[[0-9;]*m")

        def _input_height():
            # pin the field to its content (cap 8): a min/max RANGE lets the
            # HSplit stretch it to max whenever spare rows exist, opening a
            # blank gap between a challenge prompt and the chat above it.
            # Wrap-aware: a long challenge prompt on the first line (R50)
            # must not clip when it wraps at narrow widths.
            try:
                if not hasattr(self, "input"):
                    return Dimension(min=1, max=1, preferred=1)
                if self._menu_options is not None or self._editor is not None:
                    # a select() menu, or /nano (R110), owns the screen —
                    # collapse the input line so its "> " prompt isn't left
                    # dangling under it. Height 0 can upset prompt_toolkit's
                    # renderer, so keep a single invisible row and hide the
                    # prompt.
                    return Dimension.exact(1)
                cols = max(20, self.app.output.get_size().columns)
                if self._question is not None:
                    prompt_lines = _ansi.sub("", self._question).split("\n")
                else:
                    prompt_lines = [""]
                extra = len(prompt_lines) - 1    # embedded newlines
                plen = len(prompt_lines[-1]) if self._question else 2
                rows = extra
                for i, line in enumerate(self.input.document.lines):
                    # R294: the box is capped at 8 rows, so once 8 are
                    # counted nothing further can change the answer. This
                    # used to textwrap EVERY line of the draft on every
                    # frame (twice per frame) — 15ms redraws with a 100KB
                    # paste, growing linearly with the draft.
                    if rows >= 8:
                        break
                    # R171: plain char-count ceil-div undercounts against
                    # `wrap_lines=True`'s actual WORD wrap, which breaks
                    # before the column edge whenever a word wouldn't fit —
                    # a long word-heavy line at a narrow width wraps into
                    # more rows than len(line)/cols predicts, and the input
                    # box (min==max==n, no scrollback) then clips the
                    # cursor below the visible rows. `textwrap.wrap` with
                    # `break_long_words=True` mirrors that word-boundary
                    # behavior closely enough to size the box correctly.
                    content = (" " * plen if i == 0 else "") + line
                    if not content:
                        rows += 1
                        continue
                    wrapped = textwrap.wrap(
                        content, width=cols, break_long_words=True,
                        replace_whitespace=False, drop_whitespace=False)
                    rows += max(1, len(wrapped))
                n = min(max(rows, 1), 8)
                return Dimension(min=n, max=n, preferred=n)
            except Exception:
                return Dimension(min=1, max=1, preferred=1)

        self.input = TextArea(
            multiline=True, wrap_lines=True,
            height=_input_height,
            prompt=_prompt,
            password=Condition(lambda: self._secret),
            completer=_ModeCompleter(
                self, ui.SlashCompleter(self.engine.cfg.get("_base_dir"))),
            complete_while_typing=True,
            focus_on_click=True,   # a mouse click moves the input cursor
            history=self._histories["prompt"],
            style="class:input")
        self.input.control.mouse_handler = self._input_mouse_handler(
            self.input.control.mouse_handler)

        # R142b: typing dismisses a pending quit question. One Esc on an idle
        # empty prompt sets `_exit_confirm`, and nothing used to clear it but
        # the next Enter — which then consumed that Enter as the ANSWER,
        # silently discarding whatever the user had typed (not even added to
        # the history to retype). R104 removed the line-2 hint, so the state
        # was invisible while it also froze `_click_guard`. `on_text_insert`
        # (not `on_text_changed`) is the right hook: it fires for real typing
        # and pastes but NOT for the programmatic `buffer.reset()` /
        # `buffer.text = draft` that `_submit` and the ask/menu teardowns do,
        # which would otherwise clear the flag before `_submit` can read it.
        self.input.buffer.on_text_insert += lambda _: self._typed_over_exit()

        # R110: /nano's editable buffer — built once, content swapped in on
        # open. Occupies the chat area (section 1) while self._editor is
        # set; self.input (section 2) collapses to a hidden single row, same
        # pattern already used for a select() menu owning the screen.
        self._editor_area = TextArea(
            multiline=True, wrap_lines=True, style="class:chat",
            scrollbar=True, line_numbers=True)
        self._editor_area.buffer.on_text_changed += \
            lambda _buf: (setattr(self, "_nano_dirty_cache", None),
                         setattr(self, "_nano_close_confirm", False))
        # R110 follow-up: mouse-wheel scroll over the editor replaces
        # Window's own default _scroll_up/_scroll_down (see _nano_wheel_scroll
        # docstring for why — its per-tick cursor-tracking heuristic is
        # broken for wrapped long lines, which silently caps how far you
        # can actually scroll back up).
        self._editor_area.window._scroll_up = \
            lambda: self._nano_wheel_scroll(up=True)
        self._editor_area.window._scroll_down = \
            lambda: self._nano_wheel_scroll(up=False)

        kb = KeyBindings()

        # R110: every REPL-muscle-memory binding below (Enter, space,
        # backspace, arrows, digits, `!`, Ctrl+J, Escape, PageUp/Down) reads
        # or writes `self.input.buffer`/scrolls the chat pane UNCONDITIONALLY
        # — it doesn't check what's actually focused. While /nano's editor
        # owns focus, that's not "harmless no-op": it hijacks the exact keys
        # needed to edit a file (a space typed while editing silently landed
        # in the hidden, empty `self.input` instead of the file; Enter could
        # submit whatever had silently accumulated there as a chat message).
        # `filter=_no_editor` disables each binding at the prompt_toolkit
        # level (not an in-body check) so the key falls through to the
        # focused editor's own default handling instead — confirmed against
        # a real Application: this is exactly the difference between "the
        # handler runs and no-ops" (still swallows the key) and "the
        # binding is ineligible" (prompt_toolkit tries the next match).
        _no_editor = Condition(lambda: self._editor is None)
        # R211: while a select() menu owns the input line, an EDITING key must
        # not reach the buffer underneath it. The `Keys.Any` catch-all below
        # is documented as the swallow, but it is a FALLBACK — prompt_toolkit
        # sorts `Keys.Any` bindings first and calls `matches[-1]`, so any more
        # specific binding beats it. Excluding those keys by FILTER (rather
        # than an early `return` in each body) is what actually hands the
        # keystroke to `Keys.Any`, i.e. it uses the resolution order instead of
        # fighting it. Menu-DRIVING keys — enter, arrows, escape, digits — are
        # deliberately not filtered: beating the swallow is their whole job.
        _no_menu = Condition(lambda: self._menu_options is None)

        def _submit(event, line: str, force: bool = False):
            """Submit/answer the current input line under the normal single-
            line keymap; called by Enter and by Alt+Enter (multiline submit)."""
            buf = self.input.buffer
            if (line.strip() and self._question is None
                    and not self._secret and not self._exit_confirm):
                buf.append_to_history()           # up-arrow recall, persisted
            buf.reset()
            if self._exit_confirm:                # answer to "exit? [y/N]"
                self._exit_confirm = False
                if line.strip().lower() in ("y", "yes"):
                    event.app.exit()
                else:
                    self.append(dim("· staying\n"))
                return
            if self._question is not None:        # answer a blocking ask
                q = self._question               # echo Q+A into the transcript
                self.append(q + (dim(line) if not self._secret else dim("•••"))
                            + "\n")
                self._answers.put(line)
                return
            if self._bash_mode:                   # run locally, stay in bash mode
                if line.strip():
                    self.append(f"\n{GREEN}{BOLD}$ {RESET}{line}\n")
                    self.scroll_end()
                    if self._busy:
                        # R245: don't queue behind whatever the main worker
                        # is doing — run it now, on the side worker, so
                        # "is it done yet?" never has to wait for the thing
                        # it's asking about.
                        self._note_if_side_busy()
                        self._side_inbox.put(("bash", line))
                    else:
                        self._inbox.put("!" + line)  # worker's `!` path
                return
            if not line.strip():
                return
            self.append(f"\n{CYAN}{BOLD}> {RESET}{line}\n")
            self.scroll_end()
            if force:
                self._route_submitted_line(line, True)
            else:
                self._route_submitted_line(line)

        def _line_text() -> str:
            # R697: `\\n` is a newline in a prompt; in a shell command, an
            # answer or a secret it is part of what was typed
            text = self.input.buffer.text
            raw = self._bash_mode or self._question is not None or self._secret
            return text if raw else ui._expand_newlines(text)

        @kb.add("enter", filter=_no_editor)
        def _(event):
            if self._menu_options is not None:     # select()-mode menu
                self._resolve_menu(self._menu_index)
                return
            buf = self.input.buffer
            st = buf.complete_state
            if st and st.current_completion:      # menu open → accept entry
                buf.apply_completion(st.current_completion)
                return
            # R347: typing a command name and exactly ONE suggestion fits —
            # Enter chooses it. A command that needs no parameters runs; one
            # that takes parameters (or is destructive, or is a skill) is only
            # typed in, with a trailing space, and waits for the user.
            only = self._sole_command_completion()
            if only is not None:
                name = only.lstrip("/")
                if name in ui.COMMAND_INFO and name not in ui.TYPED_ONLY_COMMANDS:
                    buf.reset()
                    _submit(event, "/" + name)
                else:
                    buf.text = "/" + name + " "
                    buf.cursor_position = len(buf.text)
                return
            if self.engine.multiline and self._question is None:     # R697: Enter answers a question
                buf.insert_text("\n")
                return
            _submit(event, _line_text())

        # R348, R640: force the line into the running turn. Ctrl+G reaches every
        # terminal; macOS takes Ctrl+Space (input sources) and Option+Space
        # (a no-break space); Ctrl+Enter only those that report it (kitty, WezTerm,
        # iTerm2/xterm with modified-key reporting on) — the rest send a plain
        # Enter, which cannot be told apart.
        @kb.add("c-g", filter=_no_editor & _no_menu)
        @kb.add(Keys.ControlAt, filter=_no_editor & _no_menu)
        @kb.add(_CTRL_ENTER_KEY, filter=_no_editor & _no_menu)
        def _(event):
            if self._question is None and not self._bash_mode:
                if not self.input.buffer.text.strip() and self._inject_queued():
                    return
                _submit(event, ui._expand_newlines(self.input.buffer.text), True)

        @kb.add("escape", "enter", filter=_no_editor)
        def _(event):
            # Alt+Enter submits when in multiline mode; ignore otherwise
            if not self.engine.multiline:
                return
            _submit(event, _line_text())

        @kb.add("escape", "m", filter=_no_editor)
        def _(event):
            self.engine.set_multiline(not self.engine.multiline)
            self.fe.notify(f"multiline {'ON (Enter newline, Alt+Enter submit)' if self.engine.multiline else 'OFF'}")

        @kb.add("space", filter=_no_editor & _no_menu)
        def _(event):
            buf = self.input.buffer
            if (not self._bash_mode and self._question is None and not self._secret
                    and ui._expand_typed_newline(buf)):
                return
            buf.insert_text(" ")

        @kb.add("c-j", filter=_no_editor & _no_menu)          # Ctrl+J newline
        def _(event):
            self.input.buffer.insert_text("\n")

        @kb.add("c-c", filter=_no_editor)
        def _(event):
            self.input.buffer.reset()             # Esc owns cancel, not Ctrl+C

        @kb.add("?", filter=Condition(self._click_guard))
        def _(event):
            # TUI: help is a toggle on an empty prompt, not a line submission.
            self._help_visible = not self._help_visible
            if not self._help_visible:
                self.app.layout.focus(self.input)
            self.app.invalidate()

        @kb.add("!", filter=_no_editor)
        def _(event):
            # `!` on an EMPTY prompt enters persistent bash mode ($); anywhere
            # else it's a literal `!`. Swallowed during a menu (like Keys.Any).
            buf = self.input.buffer
            if self._menu_options is not None:
                return
            if (not self._bash_mode and not buf.text and self._question is None
                    and not self._secret and not self._exit_confirm):
                self._bash_mode = True
                self.app.invalidate()
            else:
                buf.insert_text("!")

        @kb.add("backspace", filter=_no_editor & _no_menu)
        def _(event):
            # backspace on an empty `$` prompt leaves bash mode; else normal
            buf = self.input.buffer
            if self._bash_mode and not buf.text:
                self._bash_mode = False
                self.app.invalidate()
            elif buf.selection_state is not None:
                # a selection (e.g. the whole-draft selection from a
                # double-click, R135a) must be deleted wholesale, not
                # decremented one char before the cursor.
                buf.cut_selection()
            else:
                buf.delete_before_cursor(count=event.arg)
                # prompt_toolkit only re-triggers `complete_while_typing` on
                # INSERT (Buffer.insert_text's on_text_insert hook) — any
                # text change, including this delete, unconditionally clears
                # complete_state (Buffer._text_changed) and nothing restarts
                # it. So backspacing mid `/command` (or after committing a
                # completion, which also plants the cursor via delete-free
                # text replacement) killed the popup for the rest of the
                # line: the next character typed inserts fine and normally
                # would reopen it, but by then `_text_changed` already fired
                # for the backspace with no completer callback attached, so
                # nothing was listening. Explicitly restart it here so typing
                # after a backspace behaves like typing after nothing.
                if buf.complete_while_typing():
                    buf.start_completion(select_first=False)

        @kb.add("escape", filter=_no_editor)
        def _(event):
            if self._help_visible:
                self._help_visible = False
                self.app.layout.focus(self.input)
                self.app.invalidate()
                return
            self._on_escape(event.app.exit)

        @kb.add("up", filter=_no_editor)
        def _(event):
            # select()-mode menu → move the pointer; completion menu open →
            # navigate it; an EMPTY prompt → recall history (REPL muscle
            # memory); otherwise move the cursor within the draft.
            #
            # R98: this used to key off cursor_position_row == 0 alone, so
            # up-arrow on line 2 of an unrelated multi-line draft (say, a
            # pasted error log) that happened to put the cursor back on row
            # 0 would jump straight into command history, discarding the
            # user's place in their own draft. History recall is now gated
            # on the DRAFT being empty, not on which row the cursor sits
            # on — an in-progress multi-line draft never gets clobbered by
            # a stray up-arrow, and going up from row 2 to row 1 of that
            # draft behaves like every other multi-line text field.
            if self._menu_options is not None:
                self._menu_index = (self._menu_index - 1) % len(self._menu_options)
                self.app.invalidate()
                return
            buf = self.input.buffer
            if buf.complete_state:
                buf.complete_previous()
            elif not buf.text:
                buf.history_backward()
            else:
                buf.cursor_up()

        @kb.add("down", filter=_no_editor)
        def _(event):
            # R98: same fix as "up", symmetrically — gated on an EMPTY
            # draft, not on which row the cursor is on.
            if self._menu_options is not None:
                self._menu_index = (self._menu_index + 1) % len(self._menu_options)
                self.app.invalidate()
                return
            buf = self.input.buffer
            if buf.complete_state:
                buf.complete_next()
            elif not buf.text:
                buf.history_forward()
            else:
                buf.cursor_down()

        def _digit_handler(n: int):
            def _(event):
                # select()-mode menu → jump straight to option n and confirm;
                # otherwise behave like ordinary self-insert
                if self._menu_options is not None:
                    # R150c: an OUT-OF-RANGE digit used to fall through to
                    # insert_text, straight into the buffer the menu is
                    # rendered on top of — invisible, since `_input_height`
                    # collapses the input line to one hidden row while a menu
                    # is open. `5` on a 2-option "Cancel this?" left a stray
                    # `5` in the prompt afterwards (`_open_ui_menu` has no
                    # save/restore of the draft, unlike `select_menu`). The
                    # Keys.Any fallback below exists to swallow exactly this,
                    # but a digit binding is more specific and wins.
                    if n <= len(self._menu_options):
                        self._resolve_menu(n - 1)
                    return
                self.input.buffer.insert_text(str(n))
            return _

        for _n in range(1, 10):
            kb.add(str(_n), filter=_no_editor)(_digit_handler(_n))

        @kb.add(Keys.Any, filter=Condition(lambda: self._menu_options is not None))
        def _(event):
            # while a select() menu owns the input line it is a pure chooser:
            # arrows/enter/esc/digits are bound above; every other key (letters,
            # space, backspace, paste) must be swallowed so nothing leaks into
            # the buffer rendered underneath the menu. Keys.Any is a fallback —
            # it only fires when no more-specific binding matched.
            pass

        @kb.add("pageup", filter=_no_editor)
        def _(event):
            self.scroll_by(-_PAGE_STEP)

        @kb.add("pagedown", filter=_no_editor)
        def _(event):
            self.scroll_by(_PAGE_STEP)

        @kb.add("escape", "end", filter=_no_editor)
        def _(event):
            self.scroll_end()

        def status():
            import time
            if self._editor is not None:
                # "type 2" toolbar (R110): while /nano owns the screen, the
                # status bar shows save/close actions instead of the usual
                # model/session-id/copy links + tooltip row
                return self._nano_status_fragments()
            try:
                s = self.engine.context_stats()
                used = f"{s.used / 1000:.1f}k" if s.used >= 1000 else str(s.used)
                # R135e/R168: the price is its own `│` section, bare, only
                # rendered when known (a local model reports none) — built
                # further down as its own clickable fragment now, not a
                # plain string spliced into the separator.
                warn = "  ⚠ context >80% — /compact?" if s.pct >= 80 else ""
                ml = " │ multiline" if self.engine.multiline else ""
                # R262: this MUST stay visible for as long as the flag is on
                # — it silences the one thing standing between the model and
                # every gated tool call it wants to run. A session toggle
                # with no on-screen reminder is exactly how someone leaves
                # it on past the task they turned it on for.
                aa = "  ⚠ auto-approve ON" if self.engine.auto_approve else ""
                if getattr(self.engine, "plan_mode", False):
                    aa += "  ✎ plan mode"
                # R155: the session id is no longer rendered on the bar — it
                # moved into the copy picker, which reads it from
                # engine.session.id at pick time
                mode_txt = "bash mode" if self._bash_mode else "prompt mode"
                draft_tokens = ""
                if (not self._bash_mode and not self._secret
                        and self._question is None):
                    text = self.input.buffer.text
                    # R455 (#30): labelled, and not for a /command (`/` alone read "↑0")
                    n = ui.estimate_tokens(text) if text.strip() else 0
                    if n and not text.lstrip().startswith("/"):
                        draft_tokens = f"draft {n} tok"
                draft_part = f" - {draft_tokens}" if draft_tokens else ""
                # R352: session-average generation speed, once measured
                tps_part = f" │ {s.tok_per_s:.0f} t/s" if getattr(s, "tok_per_s", None) else ""
                mode_click = (self._leave_bash_mode_click() if self._bash_mode
                              else self._enter_bash_mode_click())
                lh = getattr(self.engine, "last_health", None)
                down = bool(lh) and not lh.get("ok") \
                    and lh.get("model") == self.engine.current.get("model")
                frags = [("class:status", " "),
                         ("class:status.busy" if down else "class:status.id",
                          ("✘ " if down else "")
                          + self._short_model(s.model, s.local_model),
                          self._open_model_picker())]
                if s.cost_known:
                    # R168: the price is now its own clickable/underlined
                    # link (same `class:status.id` every other status-bar
                    # button uses) — tapping it is /cost, same as tapping
                    # the ctx gauge below is /context.
                    frags += [("class:status", " │ "),
                              ("class:status.id", f"${s.cost_usd:.2f}",
                               self._cost_report_click())]
                frags += [
                         # R135c: the ctx gauge IS the cost-tree link — it
                         # already names what the tree breaks down, so a
                         # separate " cost tree" label was a second word for
                         # the same thing on a row that has to fit 80 cols
                         # (R134g). `│` separates it from the model name, the
                         # row's other click target, so the two read as two
                         # buttons rather than one run-on label.
                         ("class:status", " │ "),
                         ("class:status.id",
                          f"ctx {used}/{s.limit / 1000:.0f}k "
                          f"- {s.pct:.0f}%", self._cost_tree_click()),
                         ("class:status", f"{draft_part}{tps_part} │ "),
                         ("class:status.id", mode_txt, mode_click),
                         ("class:status", " │ "),
                         # R155: one button, a picker behind it — replaces
                         # "session id" / "copy last" / "copy all" / "copy
                         # selected". The selection-aware row still only
                         # appears when there IS a selection; it's now a menu
                         # row rather than a fifth button.
                         ("class:status.id", "copy",
                          self._copy_menu_click())]
                # R159: how many times this session has been folded, live.
                # Rendered only when it has happened — a permanent `⤵0` is
                # noise on the overwhelmingly common path, and the bar has to
                # fit 80 cols (R134g). Clickable: it asks whether to fold
                # again, which is the action you want the moment you notice
                # the number climbing.
                if s.compactions:
                    frags.append(("class:status", " │ "))
                    frags.append(("class:status.id", f"⤵{s.compactions}",
                                  self._compactions_click()))
                if self._has_checkpoints:
                    frags.append(("class:status", " │ "))
                    frags.append(("class:status.id", "undo",
                                  self._undo_click()))
                if ml:
                    frags.append(("class:status", ml))
                if warn:
                    frags.append(("class:status", warn))
                if aa:
                    frags.append(("class:status", aa))
            except Exception as e:
                # R212: still never crash the render — the status bar repaints
                # on a timer and an exception here would take the app down.
                # But the old fallback was SILENT: any bug in the block above
                # showed only as a bar that mysteriously read " aurora", with
                # nothing logged and nothing to go on. That is not
                # hypothetical — `MEMORY/bugs/20260715_120000_tui_status_token_
                # int_crash` records exactly such a crash
                # (`live_token_tag` passing a char count to a function wanting
                # a string), and this handler is what a repeat of it would
                # hide.
                #
                # Marked visibly, and recorded ONCE — the bar repaints several
                # times a second, so logging every frame would bury the
                # session log in duplicates of one bug.
                frags = [("class:status", " aurora ⚠")]
                detail = f"{type(e).__name__}: {e}"
                if detail != self._status_error:
                    self._status_error = detail
                    try:
                        self.engine.session.log("error", where="status_render",
                                                error=detail)
                    except Exception:
                        pass    # diagnostics must not become the failure
            # Line 1 is identity only (model/ctx/session id). Line 2 shows the
            # tooltips by default, but any live/transient status takes it over —
            # thinking, awaiting-answer, exit-confirm, and copy notices never
            # crowd line 1, and never coexist with the tooltips.
            # R137: a blank row between them — a terminal grid has no
            # fractional line-height, so "more space between the two status
            # lines" can only mean a full row, not a few extra pixels. The
            # status window grows from 2 to 3 rows to make room for it.
            frags.append(("", "\n\n"))
            msg, ts = self._sel_notice
            esc_pending = self._esc_armed is not None \
                and time.monotonic() - self._esc_armed_at < 2
            if esc_pending and self._menu_options is None and self._esc_armed != "exit":
                # R62: the first Esc arms the gesture — say what a second
                # press within the window will open a confirm for. R104:
                # NOT for "exit" — an idle empty prompt is unambiguous
                # enough on its own that the reminder was noise; the
                # cancel/leave-bash-mode hints stay, since those happen
                # mid-work where a heads-up is more likely to matter.
                what = {"cancel": "cancel this", "bash": "leave bash mode"}.get(
                    self._esc_armed, "confirm")
                frags.append(("class:status.busy", f" Esc again to {what}"))
            elif self._exit_confirm:
                pass   # armed window expired (or R104: the "exit" hint is
                # suppressed outright) — the gesture speaks for itself
            elif self._question is not None or self._menu_options is not None:
                hint = (" select one, or ESC to cancel"
                        if self._menu_prompt == "Select model" else " select one")
                frags.append(("class:status.busy", hint))
            elif msg and time.monotonic() - ts < 4:
                frags.append(("class:status.busy", f" ✂ {msg}",
                              self._dismiss_notice_click()))
            elif self._busy:
                frame = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[self._spin % 10]
                secs = int(time.time() - self._busy_since)
                toks = self.fe.live_token_tag()
                tok_bit = f" │ {toks}" if toks else ""
                # R102: a running shell command gets its own label instead
                # of the generic phase word — see set_running_note
                phase_text = self._running_note or f"{self._phase or 'working'}…"
                frags.append(("class:status.busy",
                              f" {frame} {phase_text} "
                              f"{_fmt_secs(secs)} (Tap ESC twice to cancel){tok_bit}"))
                # R253: the side channel was invisible — `_side_busy` was set
                # and read but never rendered, so a `!`/`/status`/side-turn
                # running concurrently looked like nothing was happening
                # while the main spinner talked about something else. Esc-Esc
                # is deliberately not offered for it: that cancels the TURN.
                if self._side_busy:
                    frags.append(("class:status.hint", " │ ⇄ side"))
            elif self._side_busy:
                # R254h: the indicator above lives inside the busy branch, so
                # a side command that OUTLIVES the turn it was started behind
                # (the normal way a long `!` ends) went invisible the moment
                # the turn finished — the one state where it is the only work
                # running and the only thing the bar could be reporting.
                frags.append(("class:status.busy", " ⇄ side command running"))
            else:
                # split out of ui._FOOTER_HINT so "/ commands", the bash
                # toggle, and "? Help" are clickable — same effect as typing
                # the key. The bash toggle is "! bash" (enters bash mode) in
                # prompt mode, "> prompt" (leaves it) in bash mode; the rest
                # of the row is identical in both modes.
                if self._bash_mode:
                    toggle_text, toggle_handler = "> prompt", self._leave_bash_mode_click()
                else:
                    toggle_text, toggle_handler = "! bash", self._enter_bash_mode_click()
                # R455 (#32): most useful first, so a narrow screen cuts the
                # least useful hints (the clip works from the right)
                frags.extend([
                    ("class:status.hint", " "),
                    ("class:status.hint", "? Help", self._toggle_help_click()),
                    ("class:status.hint", " · "),
                    ("class:status.hint", "Esc cancel/clear/exit"),
                    ("class:status.hint", " · "),
                    ("class:status.hint", "/ commands", self._open_commands()),
                    ("class:status.hint", " · "),
                    ("class:status.hint", toggle_text, toggle_handler),
                    ("class:status.hint", " · "),
                    ("class:status.hint", "Ctrl+J newline",
                     self._insert_newline_click()),
                    ("class:status.hint", " · "),
                    ("class:status.hint", "\\n/\\br newline",
                     self._insert_newline_click()),
                ])
            return _clip_frags(frags, self._cols())


        # R212: the renderer is a closure over this method's locals; bind it
        # so a test can drive its failure path directly.
        self._status_render = status
        from prompt_toolkit.layout import ConditionalContainer
        menu_active = Condition(lambda: self._menu_options is not None)
        help_active = Condition(lambda: self._help_visible)
        menu_win = ConditionalContainer(
            Window(FormattedTextControl(self._menu_fragments),
                   height=lambda: Dimension.exact(self._menu_height()),
                   style="class:menu"),
            filter=menu_active)
        chat_visible = Condition(
            lambda: not self._help_visible and self._editor is None)
        editor_visible = Condition(lambda: self._editor is not None)
        editor_win = ConditionalContainer(self._editor_area,
                                          filter=editor_visible)
        help_pane = ScrollablePane(
            Window(
                FormattedTextControl(lambda: self._help_text),
                style="class:help",
                wrap_lines=False),
            show_scrollbar=True)
        self._help_pane = help_pane
        root = FloatContainer(
            HSplit([
                ConditionalContainer(chat_win, filter=chat_visible),
                ConditionalContainer(help_pane, filter=help_active),
                editor_win,
                # a select() menu renders in its own window (multi-line, one
                # option per row) directly above the input line
                menu_win,
                # while a challenge owns the input line, drop the rule so the
                # question visually attaches to the approval box above it
                ConditionalContainer(
                    Window(height=1, char="─", style="class:separator"),
                    filter=Condition(lambda: self._question is None
                                     and self._menu_options is None)),
                self.input,
                Window(height=1, char="─", style="class:separator"),
                Window(FormattedTextControl(self._status_render), height=3,
                       style="class:status"),
            ]),
            # R332: full width, so no transcript text shows through on either
            # side of the menu
            floats=[_AboveInputFloat(self, left=0, width=lambda: self._cols(),
                                     content=_completions_menu())])

        # --debug tints the two non-interactive areas so their bounds are
        # obvious: chat (group 1) and status bar (group 3) both a red tint
        # (distinct shades so the two areas stay distinguishable). Terminals
        # have no alpha — bg is opaque hex — so these are a muted-but-visible
        # tint, not a real % opacity. The input line (group 2) stays untinted.
        chat_bg = " bg:#4a1010" if self._debug else ""
        status_bg = "#5c1414" if self._debug else "#1a2020"
        style = Style.from_dict({
            "chat":          f"noinherit{chat_bg}",
            "help":          "noinherit bg:#1a2020 fg:#9ab5b5",
            "separator":     "fg:#4a5c5c",
            "status":        f"fg:#9ab5b5 bg:{status_bg}",
            "status.busy":   f"fg:#e5a000 bg:{status_bg}",
            "status.hint":   f"fg:#4a5c5c bg:{status_bg}",
            "status.id":     f"fg:#9ab5b5 bg:{status_bg} underline",
            # prompt_toolkit's DEFAULT `menu` class is bg:#888888 (grey) — the
            # menu window's class:menu inherits it and it cascades under every
            # row. Reset it so the challenge menu has no background.
            "menu":          "noinherit",
            "menu.prompt":   "fg:#e5a000 bold",
            "menu.option":   "fg:#9ab5b5",
            # selected row is marked by the ❯ pointer + a bright bold fg, NO
            # background: a bg bar quantizes to muddy grey on non-truecolor
            # terminals (white text on grey), and the pointer already shows it
            "menu.selected": "fg:ansibrightcyan bold",
            "menu.hint":     "fg:#4a5c5c",
            "think.header":  "fg:#4a5c5c",
            "think.body":    "fg:#4a5c5c",
            "link":          "fg:ansibrightcyan underline",
            # the /command + model completion dropdown: prompt_toolkit's
            # default is a light-GREY bar (bg:#aaaaaa) — retheme it dark so it
            # matches the status bar instead of looking like a stray grey box
            "completion-menu":                    "bg:#1a2020 fg:#9ab5b5",
            "completion-menu.completion":         "bg:#1a2020 fg:#9ab5b5",
            "completion-menu.completion.current": "bg:#243232 fg:ansibrightcyan bold",
            "completion-menu.meta.completion":         "bg:#1a2020 fg:#4a5c5c",
            "completion-menu.meta.completion.current": "bg:#243232 fg:#9ab5b5",
            "scrollbar.background": "bg:#1a2020",
            "scrollbar.button":     "bg:#4a5c5c",
        })

        self.app = Application(
            layout=Layout(root, focused_element=self.input),
            key_bindings=kb, style=style, output=_low_chatter_output(),
            mouse_support=True, full_screen=True)
        # prompt_toolkit's default ttimeoutlen (0.5s) is how long it waits
        # after a lone Escape to see if more bytes follow (an Alt-sequence,
        # or one of our own "escape enter"/"escape m" bindings) before
        # firing the plain "escape" binding — so EVERY Esc tap in the
        # double-tap cancel/quit gesture ate this delay on top of the
        # intentional 2s confirm window, including the second tap that
        # opens the actual confirm menu. A locally-generated Alt-sequence
        # (both bytes from one physical keypress) is delivered to the
        # terminal driver's read() as a single burst, so even a near-zero
        # timeout still resolves it correctly in practice.
        self.app.ttimeoutlen = 0.001
        # R264: ttimeoutlen is only the byte-level wait. The escape-prefixed
        # bindings above (escape+enter, escape+m, escape+end) make a bare Esc
        # a key-SEQUENCE prefix, so the KeyProcessor also holds it for
        # `timeoutlen` (default 1.0s) before firing the plain "escape"
        # binding — measured: the second tap of the double-Esc gesture fired
        # 1.003s after the keypress. An Alt+key chord arrives as one burst,
        # so a short window still completes it.
        self.app.timeoutlen = 0.05

    # ── worker: the session thread (all command/turn code runs here) ─────
    def _worker_startup(self):
        engine, fe = self.engine, self.fe
        health = self._banner()
        ui._offer_model_picker(engine, fe, health)

        import time as _t
        bp_text, bp_source = bootstrap.load(".")
        if bp_text and not engine.messages:
            first = next((l for l in bp_text.splitlines() if l.strip()), "")
            bp_url = bootstrap.source_url(".")
            self.append(f"{YELLOW}bootstrap prompt{RESET} [{bp_source}] "
                        + dim(f"{len(bp_text)} chars") + "\n"
                        + dim(f"  “{ui._short(first, 70)}”") + "\n")
            choice = ui._bootstrap_run_choice(bp_url)
            if choice in ("run", "download"):
                self._busy, self._busy_since, self._phase = True, _t.time(), "working"
                ui._run_bootstrap(engine, fe, redownload=(choice == "download"),
                                 sync=True)
                self._busy, self._phase = False, ""
                self._esc_armed = None

    def _worker(self):
        engine, fe = self.engine, self.fe
        try:
            self._worker_startup()
        except BaseException as e:       # R658: a failed header or bootstrap must not leave a dead input line
            print(f"\n{RED}✗ {e.__class__.__name__}: {e}{RESET}")
        finally:
            self._busy, self._phase = False, ""
            self._esc_armed = None

        import time
        while True:
            line = self._inbox.get()
            with self._model_lock:        # R254b — see `_defer_model`
                self._busy, self._busy_since, self._phase = \
                    True, time.time(), "working"
            try:
                if line.startswith("!"):          # local bash, no LLM (R10)
                    cmd = line[1:]
                    # a plain `cd <path>` is resolved here (it accepts an
                    # unquoted path with spaces); `cd -`, `cd $X` and any
                    # chained `cd` go to bash, whose final directory is
                    # carried over (R452)
                    cd_target = bashmode.plain_cd_target(self._bash_cd_target(cmd))
                    if cd_target is not None:
                        self._bash_state, err = bashmode.cd_into(
                            self._bash_state, cd_target)
                        print(err if err else dim(f"(cwd: {self._bash_cwd})"))
                    elif cmd.strip() in ("clear", "cls"):
                        self.clear_screen()
                    else:
                        self._run_bash(cmd)
                elif line.startswith("/"):
                    if not ui._handle_command(engine, fe, line):
                        break
                else:
                    # R96f: no thread wrapper — _worker is already off the
                    # main thread, and cancellation here is Esc-Esc's
                    # cancel_event, not Ctrl+C (see ui._run_turn's docstring)
                    ui._send_turn(engine, fe, line)
                    self._last_llm_at = time.time()
            except BaseException as e:            # never kill the session loop
                print(f"\n{RED}✗ {e.__class__.__name__}: {e}{RESET}")
            finally:
                self._busy, self._phase = False, ""
                self._esc_armed = None
                # R348: lines typed mid-turn that no tool result carried to the
                # model (the turn ended first) become the next prompt, in
                # order. A cancelled turn drops them, saying so.
                left = engine.take_steer() if hasattr(engine, "take_steer") else []
                if left:
                    if self.fe.cancel_event.is_set():
                        self.append(dim("  (turn cancelled — dropped what you typed "
                                        f"meanwhile: {' / '.join(left)})\n"))
                    else:
                        self.append(dim("  (typed mid-turn, not read in time — "
                                        "sending it as the next prompt)\n"))
                        self._inbox.put(" / ".join(left))
                # R252: a cancel belongs to the line it cancelled. Left set,
                # it makes the next line's very first question answer itself
                # (see `_await_answer`). `_send_turn` clears it per turn; a
                # slash command does not, so clear it here where every line
                # ends.
                self.fe.cancel_event.clear()
                self._apply_pending_model()   # R253
                self.app.invalidate()
        # app.loop only exists once app.run() has started on the UI thread —
        # a '/quit' typed as the very first input can race that startup and
        # find None here, killing the worker and leaving the app running
        if self.app.loop is not None:
            self.app.loop.call_soon_threadsafe(self.app.exit)
        else:
            self.app.exit()

    def _side_worker(self):
        """R245/R253: the side channel — everything submitted while the main
        worker (`_worker`, above) is busy that does NOT need to wait for it.
        `_route_submitted_line` is the sole producer and owns the decision of
        what qualifies; this just runs what it's handed, one of four kinds:

        - `bash` — a `!` command (R245, the original).
        - `cmd`  — a read-only `/command` (`ui.SIDE_SAFE_COMMANDS`).
        - `model` — `/model`, under the input-line lock, switch deferred.
        - `ask`  — a prompt, answered by `Engine.quick_ask` (no tools, not
          added to history).

        This thread marks itself `_prompt_nowait` so any `ask()`/
        `select_menu()` reached from here REFUSES rather than blocks when
        the main worker owns the input line — see `_acquire_input_line`.

        The `bash` branch is deliberately a near-duplicate of `_worker`'s own
        bash-command block rather than a shared helper: `cd`/`clear` are left
        OUT here on purpose. Both would mutate state (`self._bash_cwd`, the
        whole scrollback) the main worker reads or writes at the same time
        with no lock between the two threads — the exact race the
        single-inbox design existed to avoid in the first place. Anything
        read-only (`ps`, `tail`, `du`, tailing a download's log) is
        unaffected and is the actual use case this exists for; `cd`/`clear`
        typed here get a one-line explanation instead of silently racing or
        silently doing nothing.

        `self._bash_cwd` is read once, NOT written — same reasoning: a
        concurrent write from here could land between the main worker's own
        read and use of it."""
        self._prompt_nowait.on = True     # R253 — see _acquire_input_line
        while True:
            kind, payload = self._side_inbox.get()
            self._side_busy, self._side_kind = True, kind
            try:
                if kind == "bash":
                    self._side_run_bash(payload)
                elif kind == "cmd":
                    self._side_run_command(payload)
                elif kind == "model":
                    self._side_pick_model()
                elif kind == "ask":
                    # R254a: the routing decision was made on the UI thread
                    # when `_busy` was True; by the time it reaches here the
                    # turn may have ended — and the wait can be long, because
                    # this thread also drains `!` commands ahead of it. Left
                    # as-is, a real task typed at the end of a turn is
                    # silently answered by a toolless side turn and never
                    # enters the conversation at all. Re-validate where it is
                    # acted on, and hand it back to the main worker when
                    # there is no longer anything to work around.
                    if self._busy:
                        self._side_quick_ask(payload)
                    else:
                        self._inbox.put(payload)
            except InputLineBusy as e:    # R253 — refuse, with the reason
                print(dim(f"(not now — {e}. Try again once it finishes.)"))
            except BaseException as e:   # never kill the side worker
                print(f"\n{RED}✗ {e.__class__.__name__}: {e}{RESET}")
            finally:
                self._side_busy, self._side_kind = False, ""
                try:
                    self.app.invalidate()
                except Exception:
                    pass

    def _apply_pending_model(self) -> None:
        """R253: land a model picked mid-turn (`_side_pick_model`), now that
        the turn owning the provider/model has ended. Runs on the worker
        thread in `_worker`'s `finally`, so the switch happens where every
        other `engine` write happens — the side channel only ever parked the
        payload, it never wrote the engine itself."""
        with self._model_lock:            # R254b — see `_defer_model`
            payload, self._pending_model = self._pending_model, None
        if payload is None:
            return
        self.engine.switch_model(payload)
        print(f"{GREEN}→ {payload.get('model')}{RESET}")

    def _side_run_bash(self, cmd: str) -> None:
        """R245's original side-channel body — see `_side_worker`'s docstring
        for why `cd`/`clear` are refused here rather than run."""
        if (self._bash_cd_target(cmd) is not None
                or cmd.strip() in ("clear", "cls")):
            print(dim("(cd/clear not available on the side channel "
                      "— wait for the current command to finish, "
                      "or run it there instead)"))
            return
        self._run_bash(cmd, side=True)

    def _run_bash(self, cmd: str, side: bool = False) -> None:
        """Run one bash-mode command and show its output (R10, R452). Shared
        by the main worker and the side channel, so both get the same
        behaviour:

        - R125c: through `tools._run_command_once` (timeout, process group).
        - cancellable: Esc-Esc sets `fe.cancel_event` (main) or
          `_side_cancel` (side), polled between reads.
        - live: output appears as it arrives, in one growing entry.
        - the exit code is shown when it is not 0.
        - recorded for "copy last" (R109) on both channels.
        - the side channel reads the shell state but never writes it.

        The output is shown to the user only; it never enters the model's
        context."""
        hint = bashmode.needs_terminal(cmd)
        if hint:
            print(dim(hint))
            return
        if side:
            self._side_cancel.clear()
            cancel = self._side_cancel.is_set
        else:
            cancel = self.fe.cancel_event.is_set
        cap = min(tools.COMMAND_OUTPUT_CAP, 256 * 1024)   # live view only
        live = {"parts": [], "size": 0, "entry": None, "shown": 0.0,
                "overflow": False}

        def on_chunk(piece: str) -> None:
            if live["size"] < cap:
                live["parts"].append(piece)
            else:
                live["overflow"] = True
            live["size"] += len(piece)
            now = time.monotonic()
            if now - live["shown"] < 0.1:     # at most ~10 redraws a second
                return
            live["shown"] = now
            text = "".join(live["parts"])
            if live["overflow"]:
                text += dim("\n[… still running, more output …]")
            if live["entry"] is None:
                live["entry"] = self.append_bash_output(text)
            else:
                self.update_bash_output(live["entry"], text)

        res, state = bashmode.run(cmd, self._bash_state, cancel=cancel,
                                  on_chunk=on_chunk, carry=not side)
        if not side:
            self._bash_state = state
        # arrival order (stdout and stderr interleaved) when all of it was
        # kept; past the cap, the runner's head+tail of each stream
        body = ("".join(live["parts"]) if live["parts"] and not live["overflow"]
                else res.out).rstrip("\n")
        plain = bashmode.format_result(bashmode.Result(body, res.code, res.cancelled))
        self._last_bash_output = bashmode.plain_text(plain)
        self._last_bash_at = time.time()
        status = plain[len(body):].strip() if plain != body else ""
        shown = (body + "\n" if body.strip() else "") + (dim(status) if status else "")
        extra = bashmode.failure_hint(cmd, res.code, res.out)
        if live["entry"] is not None:
            self.update_bash_output(live["entry"], shown or dim("(no output)"))
        elif shown.strip():
            self.append_bash_output(shown)
        else:
            print(dim("(no output)"))
        if extra:
            print(dim(extra))

    def _side_run_command(self, line: str) -> None:
        """R253: a read-only `/command`, run concurrently with the turn.

        Same `ui._handle_command` the main worker calls — the safety is in
        WHICH commands reach here (`ui.SIDE_SAFE_COMMANDS`), not in a
        different, weaker implementation of them. Its exit return value is
        ignored on purpose: `/quit` and `/exit` are not side-safe, so the
        only thing that could end the session still ends it from `_worker`.
        """
        ui._handle_command(self.engine, self.fe, line)

    def _side_pick_model(self) -> None:
        """R253: `/model` while a turn is running.

        Two things have to be true at once, which is why this isn't just
        another entry in SIDE_SAFE_COMMANDS. The picker NEEDS the input line
        (it is a menu, and may go on to prompt for a missing API key), so it
        takes the lock for the whole command — and refuses, with a reason,
        if the running turn is at an approval gate holding it. And the
        switch itself must NOT land now: `Engine.send` already picked its
        provider and model for the turn in flight, so switching mid-turn
        would either do nothing visible or change the model under the next
        round of a tool loop. The pick is parked in `_pending_model` and
        applied by `_worker` when the turn ends."""
        self._acquire_input_line()
        try:
            ui._pick_model(self.engine, self.fe, on_pick=self._defer_model)
        finally:
            self._prompt_lock.release()

    def _defer_model(self, payload: dict) -> None:
        """R253: park a picked model until the running turn ends (see
        `_side_pick_model`). If the turn happens to have finished while the
        picker was open, there is nothing to defer — switch now, so the
        deferral never becomes a switch that silently didn't happen.

        R254b: that last sentence was the intent and the code contradicted
        it. "Read `_busy`, then park" is a check-then-act against
        `_apply_pending_model`'s "take, then clear" on the worker thread, and
        a park landing in between is simply lost. Both halves now run under
        `_model_lock`, so the turn either ends before this decides (and this
        switches immediately) or after it parks (and the `finally` finds the
        payload) — never between."""
        with self._model_lock:
            if self._busy:
                self._pending_model = payload
                print(dim(f"· will switch to {payload.get('model')} when the "
                          "current turn finishes"))
                return
            # switched INSIDE the lock, not after it: `_worker` claims
            # `_busy` under the same lock, so a turn cannot start in the
            # gap and read half of this switch out of `engine.current`.
            self.engine.switch_model(payload)
        print(f"{GREEN}→ {payload.get('model')}{RESET}")

    def _side_quick_ask(self, text: str) -> None:
        """R253: answer a prompt typed mid-turn, without joining the turn.

        `Engine.quick_ask` is one provider call with no tools on a snapshot
        of history — see its docstring for why a second REAL turn is not an
        option (ARCHITECTURE §6: `engine.messages` has exactly one writer).

        Labelled in the chat before the answer streams, because the
        difference is not cosmetic: this reply is not in the conversation,
        so the model will not remember it next turn, and it could not have
        run a tool to check anything it claims.

        Not rendered through `fe.on_text`: that one is the running turn's
        renderer — it closes the live think block and moves the phase to
        "generating" — so using it here would make a side answer reach in and
        end the main turn's thinking row.

        R254c/d: nor through `append()`, which was the first fix and only
        moved the same two problems one level down (it merges concurrent
        streams into one entry, and closes the think row itself). The answer
        is COLLECTED while it streams and appended once, as its own entry
        kind — see `append_side`. The cost is that a side answer lands whole
        instead of token by token; it is a short answer, and a shredded one
        rendered live is worse than a correct one rendered a beat later."""
        self.append_side(dim("  ⤷ side-turn (no tools, not saved to history)"))
        chunks: list[str] = []
        self._side_cancel.clear()      # R254i — belongs to THIS question
        text_out = self.engine.quick_ask(text, chunks.append,
                                         cancel=self._side_cancel.is_set)
        # `quick_ask` returns the assembled text; the collected chunks are the
        # fallback for a provider that streams but reports no final text
        body = text_out if text_out.strip() else "".join(chunks)
        if body.strip():
            self.append_side(body.rstrip("\n") + "\n")
        else:
            self.append_side(dim("(no answer)") + "\n")

    def _sole_command_completion(self):
        """R347: the full `/name` that the bare `/word` fragment completes to
        when exactly one suggestion fits (and it is not already complete), else
        None. Not in bash mode, with a question open, or once a space is typed."""
        if self._bash_mode or self._question is not None or self._secret:
            return None
        doc = self.input.buffer.document
        text = doc.text_before_cursor
        if not text.startswith("/") or any(c.isspace() for c in text):
            return None
        try:
            from prompt_toolkit.completion import CompleteEvent
            found = list(self.input.completer.get_completions(doc, CompleteEvent()))
        except Exception:
            return None
        if len(found) != 1:
            return None
        c = found[0]
        full = (text[:len(text) + c.start_position] + c.text).strip()
        if not full.startswith("/"):
            full = "/" + full
        return None if full == text else full

    def _cols(self) -> int:
        try:
            return max(20, self.app.output.get_size().columns)
        except Exception:
            return 80

    def _banner(self):
        import os

        from . import __version__ as version

        engine = self.engine
        h = engine.provider_health()
        mark = f"{GREEN}✔{RESET}" if h["ok"] else f"{RED}✘{RESET}"
        cols = self._cols()
        info_lines = [f"{CYAN}{BOLD}Aurora{RESET} {dim(version)}",
                      f"  model    {BOLD}{engine.current.get('model') or '(none)'}{RESET}  "
                      f"{mark} {dim(h['detail'])}",
                      *ui.diagnosis_lines(engine, h),
                      ui.core_line(engine),                           # R584
                      f"  cwd      {_ellipsize_middle(os.getcwd(), cols - 11)}",
                      f"  session  {engine.session.id}"
                      + (dim(f"  ({len(engine.messages)} messages resumed)")
                         if engine.messages else "")]
        n_ext = len(ui._extension_tool_specs())
        if n_ext:
            info_lines.append(f"  extensions  {n_ext} tool"
                              f"{'s' if n_ext != 1 else ''} loaded"
                              + (dim("  (/extensions for details)")
                                 if cols >= 70 else ""))
        info_lines.append("")
        self.append("\n".join(info_lines) + "\n")
        return h

    # ── run ───────────────────────────────────────────────────────────────
    def run(self):
        from . import keystore
        keystore.set_prompter(self.fe.ask_secret)

        real_stdout, real_input = sys.stdout, builtins.input
        real_select = ui.select
        colors.IN_TUI = True
        sys.stdout = _ChatWriter(self)
        builtins.input = lambda prompt="": self.ask(str(prompt))
        ui.select = self.select_menu
        t = threading.Thread(target=self._worker, daemon=True)
        # app.run() below owns THIS thread as the UI event loop
        self._ui_thread = threading.current_thread()
        t.start()
        threading.Thread(target=self._side_worker, daemon=True).start()  # R245

        def _ticker():   # animates the spinner / elapsed seconds while busy
            import time
            while True:
                time.sleep(0.5)
                if self._busy:
                    self._spin += 1
                    try:
                        self.app.invalidate()
                    except Exception:
                        pass
        threading.Thread(target=_ticker, daemon=True).start()

        def _pre_run_hook():
            """Install a logging exception handler so uncaught event-loop
            errors (often swallowed by prompt_toolkit's alternate-screen
            dialog) are persisted with full tracebacks for debugging."""
            import asyncio
            import datetime
            import traceback
            loop = asyncio.get_event_loop()
            original = loop.get_exception_handler()

            def _log_and_forward(loop_, context):
                try:
                    log_path = aurora_home() / "tui_crash.log"
                    log_path.parent.mkdir(parents=True, exist_ok=True)
                    # keep the recent tail only — see _truncate_crash_log
                    _truncate_crash_log(log_path)
                    with open(log_path, "a", encoding="utf-8") as f:
                        f.write(f"\n--- {datetime.datetime.now().isoformat()} ---\n")
                        msg = context.get("message", "")
                        if msg:
                            f.write(msg + "\n")
                        exc = context.get("exception")
                        if exc:
                            traceback.print_exception(
                                type(exc), exc, exc.__traceback__, file=f)
                except Exception:
                    pass
                if original is not None:
                    original(loop_, context)
                else:
                    loop_.default_exception_handler(context)

            loop.set_exception_handler(_log_and_forward)

        try:
            self.app.run(pre_run=_pre_run_hook)
        finally:
            sys.stdout, builtins.input = real_stdout, real_input
            ui.select = real_select
            colors.IN_TUI = False
        print(f"\nResume this session with:\n  aurora --resume {self.engine.session.id}")
        print("bye")


def run(engine: Engine, debug: bool = False) -> None:
    Tui(engine, debug=debug).run()
