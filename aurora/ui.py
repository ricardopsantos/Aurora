"""Terminal front end — a prompt_toolkit REPL implementing frontend.Frontend.

Owns ALL terminal I/O: streaming, footer (R13), keybindings (Shift+Enter /
Cmd+Enter newline, ? help, R18), Ctrl+C interrupt (R17), slash commands,
`!cmd` passthrough (R10), the /model picker. The engine is driven only
through its public methods.
"""

import collections
import getpass
import re
import subprocess
import sys
import threading

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.patch_stdout import patch_stdout

from . import (
    approve,
    bootstrap,
    clipboard,
    extensions,
    gitcommit,
    keystore,
    mdrender,
    rewind,
    skills,
    tokens,
    tools,
)
from . import session as sessions
from .colors import (
    BOLD,
    CYAN,
    DIM,
    GREEN,
    MAGENTA,
    RED,
    RESET,
    YELLOW,
    colour_diff,
    dim,
    strip_dangerous_escapes,
    visible,
)
from .engine import Engine, _assistant_text
from .paths import aurora_home, starts_with_path, write_text_atomic

HELP = f"""\
{BOLD}plain text{RESET}            talk to the model (paste is safe)
{CYAN}/<command> help{RESET}       full description of that one command (alias: `man`)
{BOLD}!{RESET} / {BOLD}!cmd{RESET}              bash: `!` on an empty line enters bash mode ($);
                      each Enter runs a shell command locally, no LLM
                      (Esc or empty backspace exits). Classic REPL: `!cmd`
{CYAN}/model{RESET}                model picker (OpenRouter $ · local free)
{CYAN}/model add <url>{RESET}      add an OpenRouter model (page URL or org/model id)
                      to config.yaml and switch to it
{CYAN}/model remove <name>{RESET}  remove a configured model (URL or exact name; `rm`
                      works too) — removing the current one falls back
{BOLD}Alt+M{RESET}                 toggle multiline mode (Enter inserts a newline;
                      Alt+Enter submits)
{BOLD}\\n{RESET} / {BOLD}\\br{RESET}              type these in prose to insert a newline
{BOLD}Ctrl+J{RESET}                insert a newline
{BOLD}?{RESET}                     open this help menu (on an empty prompt)
{BOLD}Esc{RESET}                   TUI only — press twice within 2s to open a Yes/No
                      question: cancel busy work · leave bash mode · quit
                      (idle, empty prompt). A single Esc still clears input /
                      closes a menu / hides help. Classic REPL has no Esc
                      binding: Ctrl+C interrupts, /quit quits at once
{CYAN}/compact  /clear{RESET}      summarize-and-continue · start fresh
{CYAN}/reset{RESET}                clear history + system prompt; offers to re-run /bootstrap
{CYAN}/copy [what]{RESET}          copy to the clipboard (SSH-safe): the last reply, or
                      N (Nth-last reply) · turn · full · all · bash · last
{CYAN}/redact on|off{RESET}        secret-in-prompt/tool-output detection (default ON, persisted)
{CYAN}/status{RESET}               is the current model's backend up and ready?
{CYAN}/cost{RESET}                 per-model token + $ breakdown across EVERY session on this
                      machine — for one session's breakdown, {CYAN}/context <id>{RESET}
{CYAN}/cache on|off{RESET}         prompt caching: mark the system prompt cacheable so the
                      bootstrap preamble isn't re-billed every tool iteration
{CYAN}/autocompact on|off{RESET}   silently fold older history once context nears the limit
{CYAN}/fallback on|off{RESET}      retry a failed turn on the next configured model
                      (off by default); recent turns stay raw, /compact
                      still folds everything on demand
{CYAN}/thinking{RESET}             toggle live dim reasoning stream (TUI: click a
                      "thought for Ns" row to expand/collapse it any time)
{CYAN}/markdown{RESET}             toggle pretty rendering (bold/code/bullets) vs raw text
{CYAN}/allowlist{RESET}            show the persistent approval allowlist
{CYAN}/denylist{RESET}             show tool calls always denied by policy (never asked
                      again) — set from the approval prompt's "Always DENY"
{CYAN}/rewind [id]{RESET}          restore the tree to a pre-mutation checkpoint
{CYAN}/undo{RESET}                 revert just the LAST mutation, not the whole tree
{CYAN}/diff{RESET}                 show what the last turn actually changed
{CYAN}/resume  /export{RESET}      pick a past session · dump conversation as markdown
{CYAN}/search text{RESET}          search every session log for text, resume a hit
{CYAN}/skills  /name args{RESET}   list skills · run one
{CYAN}/extensions{RESET}           list loaded extension tools (bundled + your own
                      ~/.aurora/extensions/) and how to add one
{CYAN}/extensions new name{RESET}  scaffold a SPEC/RUNNERS template into
                      ~/.aurora/extensions/name.py
{CYAN}/bootstrap{RESET}            run the saved bootstrap prompt (set/show/clear to manage;
                      set accepts a local file OR a URL — startup offers
                      cached vs re-download for a URL-sourced prompt)
{CYAN}/nano <file>{RESET}          TUI only — open a text file (.txt/.md/.json/.yml/
                      .yaml/.xml/.sh, up to 1MB) in the built-in editor;
                      clicking a matching filename in bash-mode output
                      opens it the same way
{CYAN}/help  /quit{RESET}          this help · quit immediately (Esc Esc asks first)"""


# R455 (#28): the TUI's `?` screen: TUI keys only, grouped, one line each.
# Details stay in `/<command> help`; the classic REPL keeps HELP above.
TUI_HELP = f"""\
{BOLD}Basics{RESET}
{BOLD}plain text{RESET}            talk to the model (paste is safe)
{BOLD}/{RESET}                     commands (Tab completes) · {CYAN}/<command> help{RESET} for details
{BOLD}!{RESET}                     bash mode ($): run shell commands, no model
{BOLD}?{RESET}                     this help (on an empty prompt)

{BOLD}Keys{RESET}
{BOLD}Esc{RESET}                   clear input · close a menu · hide this help
{BOLD}Esc Esc{RESET}               cancel busy work · leave bash mode · quit (asks first)
{BOLD}Ctrl+J{RESET}                newline (or type {BOLD}\\n{RESET} / {BOLD}\\br{RESET})
{BOLD}Alt+M{RESET}                 multiline mode: Enter newline, Alt+Enter submits

{BOLD}Commands{RESET}
{CYAN}/model{RESET}                pick a model · {CYAN}/model add <url>{RESET} · {CYAN}/status{RESET}
{CYAN}/compact  /clear{RESET}      summarize and continue · start fresh
{CYAN}/copy [what]{RESET}          last reply · N · turn · full · all · bash · last
{CYAN}/undo  /rewind  /diff{RESET} undo the last change · restore a checkpoint · show changes
{CYAN}/resume  /search{RESET}      pick a past session · search all sessions
{CYAN}/plan  /auto-approve{RESET}  read-only planning · skip approval prompts
{CYAN}/thinking  /markdown{RESET}  show reasoning live · pretty rendering [on|off]
{CYAN}/cost  /context{RESET}       spending across sessions · what fills the context
{CYAN}/skills  /extensions{RESET}  list skills · list extension tools
{CYAN}/nano <file>{RESET}          edit a text file (click a file name in bash output too)
{CYAN}/help  /quit{RESET}          every command · quit"""


def help_text() -> str:
    return HELP


class TerminalFrontend:
    """The Frontend implementation (see frontend.py for the contract)."""

    def __init__(self, show_thinking: bool = False, render_md: bool = True):
        self.cancel_event = threading.Event()
        self.show_thinking = show_thinking   # live dim stream vs marker only
        self.render_md = render_md           # pretty markdown (display only)
        self.think_buffer = ""               # last turn's reasoning, for /copy-last
        self._think_marker_shown = False
        self._mdbuf = ""
        self._md = mdrender.LineRenderer()

    def begin_turn(self) -> None:
        self.think_buffer = ""
        self._think_marker_shown = False
        self._mdbuf = ""
        self._md = mdrender.LineRenderer()

    def end_turn(self) -> None:
        """Flush a trailing partial line of the markdown buffer."""
        if self._mdbuf:
            sys.stdout.write(self._md.render(self._mdbuf))
            sys.stdout.flush()
            self._mdbuf = ""

    def _flush_partial_text(self) -> None:
        """R288: emit the held-back partial line (markdown renders whole
        lines, so `on_text` keeps an unterminated tail in `_mdbuf`) BEFORE
        any other output. Models usually narrate without a trailing newline
        right before a tool call; left buffered, that narration printed
        AFTER the tool block and glued onto the next round's text."""
        if self._mdbuf:
            sys.stdout.write(self._md.render(self._mdbuf) + "\n")
            sys.stdout.flush()
            self._mdbuf = ""

    # streaming
    def on_text(self, chunk: str) -> None:
        # R206: the TUI has stripped these since R170l/R171, but this
        # frontend writes STRAIGHT to the terminal — there is no
        # prompt_toolkit between the model and the emulator here, so an OSC 52
        # in a reply does not merely get stored, it actually sets the user's
        # clipboard. Same rule, the more exposed of the two frontends.
        chunk = strip_dangerous_escapes(chunk)
        if self._think_marker_shown and not self.show_thinking:
            self._think_marker_shown = False
            sys.stdout.write("\n")           # separate answer from the marker
        if not self.render_md:
            sys.stdout.write(chunk)
        else:
            # render whole lines as they complete; hold the partial tail
            self._mdbuf += chunk
            while "\n" in self._mdbuf:
                line, self._mdbuf = self._mdbuf.split("\n", 1)
                sys.stdout.write(self._md.render(line) + "\n")
        sys.stdout.flush()

    def on_think(self, chunk: str) -> None:
        chunk = strip_dangerous_escapes(chunk)   # R206, and R204's channel
        self.think_buffer += chunk
        if self.show_thinking:
            sys.stdout.write(f"{DIM}{chunk}{RESET}")
            sys.stdout.flush()
        elif not self._think_marker_shown:
            sys.stdout.write(dim("(thinking… — /copy turn includes it, "
                                 "or /thinking to stream it live)"))
            sys.stdout.flush()
            self._think_marker_shown = True

    def on_tool_start(self, name: str, args: dict) -> None:
        self._flush_partial_text()                          # R288
        print(f"\n{CYAN}⚙ {name}{RESET}")
        for k, v in args.items():
            # R206: tool ARGUMENTS are model-authored too — echoing them back
            # unfiltered is the same channel as echoing its reply.
            print(f"  {dim(k)}: {visible(v)}")               # R287

    def on_tool_result(self, name: str, output: str) -> None:
        self._flush_partial_text()                          # R288
        # R206: this is the subprocess output R170l stripped for the TUI.
        head = strip_dangerous_escapes(output).strip().splitlines()
        shown = "\n".join(head[:6])
        more = f"\n  … +{len(head) - 6} lines" if len(head) > 6 else ""
        print(dim(f"  ↳ {shown}{more}"))

    def notify(self, message: str) -> None:
        self._flush_partial_text()                          # R288
        # R455 (#27): a retry line continues the notice above it, no blank line
        gap = "" if " — retrying (attempt " in message else "\n"
        print(f"{gap}{YELLOW}· {message}{RESET}")

    # prompts (called from the worker thread; main thread is join-waiting)
    def approve(self, tool: str, args: dict, diff: str) -> tuple[str, str]:  # noqa: C901
        print(f"\n{MAGENTA}{BOLD}── approval: {tool} ─────────────────────{RESET}")
        # R287: everything shown at the gate goes through `visible()` —
        # model-authored text must not be able to hide part of itself.
        V = visible
        if tool == "run_command":
            print(f"  {BOLD}$ {V(args.get('command', ''))}{RESET}")
            _show_exec_context(args, V)
        elif tool == "wait_until":
            # bug fix: this used to fall through to the generic `path` branch
            # below, which is empty for wait_until — the command being
            # polled (and now, its optional `then` follow-up) never showed
            # at the approval prompt at all.
            print(f"  {BOLD}$ {V(args.get('command', ''))}{RESET}")
            if args.get("then"):
                print(f"  {dim('then:')} {BOLD}{V(args['then'])}{RESET}")
            _show_exec_context(args, V)
        elif tool == "cancel_command":
            # R246: the generic `path` branch below is empty for this tool
            # (its arg is job_id, not path/command) — without this the
            # approval prompt showed nothing to approve.
            print(f"  {BOLD}kill background job {V(args.get('job_id', ''))}{RESET}")
        elif tool == "web_fetch":
            # R283: gated only for a private/local host or a URL carrying a
            # query string — say which, so the user can judge the risk
            print(f"  {BOLD}GET {V(args.get('url', ''))}{RESET}")
            print(dim("  (asked because it targets a private/local address, "
                      "sends a query string, or carries data-like path/host "
                      "parts)"))
        elif tool.startswith("mcp_"):
            # R119: MCP tool args rarely have a "path"/"command" key the
            # generic branch below expects — show them as key: value instead,
            # same shape as on_tool_start's own tool-call rendering
            for k, v in args.items():
                print(f"  {dim(V(k))}: {V(v)}")
        else:
            print(f"  {BOLD}{V(args.get('path', ''))}{RESET}")
            if not diff:                # R699: an extension's tool has no diff: what it is called with is what is approved
                for k, v in args.items():
                    if k != "path":
                        print(f"  {dim(V(k))}: {V(v)}")
        if diff:
            print(colour_diff(V(diff)))
        # R335: say how far "always" reaches before it is saved
        try:
            _rule, _scope = approve.rule_scope(tool, args)
        except Exception:
            _rule, _scope = "", ""
        _always = "Always allow this (remember)"
        if _rule:
            _always += f" — saves `{V(_rule)}` ({_scope})"
        key = select("Approve?", [
            ("y", "Yes, run once"),
            ("o", "Yes, and turn auto-approve ON (this session)"),
            ("t", "Allow for this session only (not saved)"),
            ("a", _always),
            ("n", "No, skip"),
            ("d", "Always DENY this (blocklist — never ask again)"),
            ("s", "Stop the agent"),
            ("c", "Comment — steer the model instead"),
            ("e", "Explain — describe what this will do, then ask again"),
        ], eof_key="s")   # R214: no user left to ask — stop, never approve
        note = ""
        if key == "c":
            note = input(f"{YELLOW}guidance for the model:{RESET} ").strip()
        return key, note

    def _ask_keep_going(self, prompt: str, allow_silent: bool = False):
        """Backs ask_continue (iteration cap) — same menu, same
        guidance-comment path. `allow_silent` adds a "don't ask again this
        turn" option."""
        options = [
            ("y", "Yes, keep going"),
            ("n", "No, stop here"),
            ("c", "Comment — steer the model instead"),
        ]
        if allow_silent:
            options.insert(1, ("k", "Keep going — don't ask again this turn"))
        key = select(prompt, options, eof_key="n")   # R214: EOF stops
        if key == "c":
            note = input(f"{YELLOW}guidance for the model:{RESET} ").strip()
            return True, note
        if key == "k":
            return "silent", ""
        return key == "y", ""

    def ask_continue(self, iterations: int):
        # R171/I2: `iterations` is `Turn.iterations` — it counts REQUEST
        # rounds (agent.py increments it once per `provider.turn` call),
        # including a round with zero tool calls (rare) and the R5
        # corrective-retry round, not "rounds that actually called a tool".
        # "request rounds" says what's really being counted.
        return self._ask_keep_going(
            f"{iterations} request rounds — continue?", allow_silent=True)

    def ask_secret(self, label: str) -> str:
        return getpass.getpass(label).strip()

    def secret_challenge(self, context: str, matches: list,
                         source_text: str = "") -> str:
        from . import secrets as secretscan
        if context == "prompt":
            where = "your prompt"
        elif context == "reply":
            where = "the assistant's reply"
        elif context == "commit diff":            # R284
            where = "the staged diff /commit would send to the model"
        elif context.startswith("write:"):
            where = f"the `{context[len('write:'):]}` call about to run"
        else:
            where = f"`{context[5:]}` output"
        # "v" (feature request, 2026-07-27): toggles masking the token itself
        # in the lines below — a re-render-and-reask loop, same shape as the
        # approval gate's "e"xplain option, so the challenge stays open
        # rather than the toggle silently becoming a terminal answer.
        masked = False
        while True:
            print(f"\n{RED}{BOLD}── possible secret detected — {where} ────{RESET}")
            print(f"  {secretscan.preview(matches)}")
            if source_text:
                for line in secretscan.format_matches(source_text, matches,
                                                       mask=masked):
                    print(f"  {line}")
            choice = select("What should Aurora do?", [
                ("redact", "Replace with <secret> and continue"),
                ("keep", "Keep as-is and continue"),
                ("always", "Always allow this value — never flag it again"),
                ("v", ("Show" if masked else "Mask")
                     + " the token (safe for a shared screen)"),
                ("stop", "Stop"),
            ], eof_key="stop")   # R214: never "keep" a secret unattended
            if choice == "v":
                masked = not masked
                continue
            return choice

    def on_usage(self, input_tokens: int, output_tokens: int) -> None:
        """Classic REPL ignores per-request usage; token accounting lives
        in the engine/session log."""

    def invalidate_status(self) -> None:
        """No-op: the classic REPL has no persistent status bar to redraw
        (R154). The engine-side gauge update it accompanies still happens —
        this is only the "now repaint it" half."""

    def update_menu_labels(self, prompt: str,
                           options: list[tuple[str, str]]) -> bool:
        """No-op: the classic REPL's `select()` already PRINTED its numbered
        list, so there's nothing to relabel in place — a background price
        refresh (`/model`) simply shows up the next time the picker is opened.
        The TUI overrides this to repaint the open menu."""
        return False

    def cancelled(self) -> bool:
        return self.cancel_event.is_set()


def select(prompt: str, options: list[tuple[str, str]],
          default_index: int | None = None,
          eof_key: str | None = None) -> str:
    """Numbered-menu choice. `options` is [(key, label), ...]; returns the
    chosen key. `default_index`, if given, is annotated "(current)" and is
    what a blank Enter accepts — opt-in, so approve/confirm-style callers that
    DON'T pass it keep blank-Enter re-prompting (an accidental Enter must
    never silently pick "yes" on an approval challenge). The TUI
    monkeypatches this name (same trick as `builtins.input`) to render an
    arrow-key-navigable menu instead, pre-highlighted on `default_index`.

    R214: `eof_key` is what to return when `input()` hits EOF — Ctrl+D at the
    menu, or piped/CI input running out. It used to propagate `EOFError`
    straight out of the approval gate and kill the session with a traceback,
    mid-turn. It cannot be handled by looping, the way a blank Enter is: EOF
    repeats instantly, so re-prompting spins forever.

    It is a required decision rather than a default, and for the same reason
    blank-Enter re-prompts here: the safe answer differs per menu and only the
    caller knows it — for an approval that is "stop", never "yes". A caller
    that passes nothing gets the `EOFError` re-raised, which the REPL loop now
    ends the session on cleanly instead of tracebacking."""
    print(f"\n{YELLOW}{prompt}{RESET}")
    for i, (_, label) in enumerate(options, 1):
        mark = " (current)" if default_index is not None and i - 1 == default_index else ""
        print(f"  {i}. {label}{mark}")
    valid_keys = {k.lower() for k, _ in options}
    while True:
        try:
            raw = input(f"{YELLOW}› {RESET}").strip()
        except EOFError:
            if eof_key is None:
                raise
            print(f"  {DIM}(end of input — {eof_key}){RESET}")
            return eof_key
        if not raw:
            if default_index is not None:
                return options[default_index][0]
            continue
        if raw.isdecimal() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1][0]
        if raw.lower() in valid_keys:
            return next(k for k, _ in options if k.lower() == raw.lower())
        print(f"  {DIM}invalid choice — enter a number 1-{len(options)}{RESET}")


def confirm(prompt: str, default_yes: bool = True) -> bool:
    """A yes/no challenge as a numbered menu (never a bare text prompt). The
    default option is listed first so it is highlighted and Enter picks it —
    preserving the old '[Y/n]' / '[y/N]' default-on-empty behaviour."""
    opts = ([("y", "Yes"), ("n", "No")] if default_yes
            else [("n", "No"), ("y", "Yes")])
    # R214: EOF is "no" regardless of the default — an unattended confirm must
    # not act, and every caller here guards something that writes or spends.
    return select(prompt, opts, eof_key="n") == "y"


def _short(v, n: int = 60) -> str:
    s = str(v).replace("\n", "⏎")
    return s if len(s) <= n else s[:n] + "…"


def _expand_typed_newline(buf) -> bool:
    """If the text immediately before the cursor is \\n or \\br (a single
    backslash, not an escaped backslash), replace it with a real newline
    and return True. Otherwise leave the buffer untouched and return False."""
    text = buf.text
    pos = buf.cursor_position
    prefix = text[:pos]
    if prefix.endswith("\\n") and not prefix.endswith("\\\\n"):
        buf.cursor_position = pos - 2
        buf.delete(2)
        buf.insert_text("\n")
        return True
    if prefix.endswith("\\br") and not prefix.endswith("\\\\br"):
        buf.cursor_position = pos - 3
        buf.delete(3)
        buf.insert_text("\n")
        return True
    return False


def _expand_newlines(text: str) -> str:
    """Replace \\n and \\br tokens with real newlines.

    A doubled backslash disables expansion: `\\\\n` and `\\\\br` become the
    literal characters `\\n` and `\\br`.

    Only *backslash* sequences expand; forward-slash /n and /br are left
    literal so they never collide with slash commands."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch != "\\":
            out.append(ch)
            i += 1
            continue
        # two leading backslashes? keep the token literal
        if i + 1 < n and text[i + 1] == "\\":
            if i + 2 < n and text[i + 2] == "n":
                out.append("\\n")
                i += 3
                continue
            if i + 3 < n and text[i + 2] == "b" and text[i + 3] == "r":
                out.append("\\br")
                i += 4
                continue
        # plain token expansion
        if i + 1 < n and text[i + 1] == "n":
            out.append("\n")
            i += 2
            continue
        if i + 1 < n and text[i + 1] == "b" and i + 2 < n and text[i + 2] == "r":
            out.append("\n")
            i += 3
            continue
        # anything else is a literal backslash
        out.append("\\")
        i += 1
    return "".join(out)


def _typed_line(line: str) -> str:
    """R699: one submitted line of the classic REPL: a shell line is kept as typed, prose expands \\n and \\br."""
    return line.strip() if line.lstrip().startswith("!") else _expand_newlines(line).strip()


_FOOTER_HINT = (" / commands · ! bash · \\n/\\br newline"
                " · Ctrl+J newline · ? Help · Ctrl+C interrupt")


# both live in tokens.py (engine-side, no UI deps — R90a); re-exported here
# because the TUI and the tests already reach for them as ui.<name>
estimate_tokens = tokens.estimate_tokens
fmt_token_count = tokens.fmt_token_count


def _footer(engine: Engine):
    """Two-line status bar under the prompt: model + context (always visible
    while typing) on top, key/command hints below."""
    def render():
        try:
            s = engine.context_stats()
        except Exception:
            return " aurora\n" + _FOOTER_HINT
        used = f"{s.used / 1000:.1f}k" if s.used >= 1000 else str(s.used)
        limit = f"{s.limit / 1000:.0f}k"
        cost = f" (${s.cost_usd:.2f})" if s.cost_known else ""
        warn = "  ⚠ context >80% — /compact?" if s.pct >= 80 else ""
        ml = " │ multiline" if engine.multiline else ""
        # R159: same rule as the TUI's `⤵N` — shown only once it has
        # happened. The classic REPL has no click target, so it is a plain
        # readout; `/compact` is typed here.
        folds = f" │ ⤵{s.compactions}" if s.compactions else ""
        draft = ""
        try:
            from prompt_toolkit.application import get_app
            text = get_app().current_buffer.text
            if text.strip():
                draft = f" (+~{estimate_tokens(text)} draft)"
        except Exception:
            pass
        model = (f"local: {s.local_model.rsplit('/', 1)[-1]}"
                if s.model == "local" and s.local_model else s.model)
        return (f" {model}{cost} │ ctx {used}/{limit}{draft} ({s.pct:.0f}%)"
                f" │ session {s.session_id}{folds}{warn}{ml}\n"
                + _FOOTER_HINT)
    return render


def _prompt_message():
    """A dim full-width rule above the input — separates the prompt area
    from the chat scroll, à la Claude Code / Copilot."""
    import shutil
    width = shutil.get_terminal_size((80, 24)).columns
    return [("fg:ansibrightblack", "─" * width + "\n"),
            ("bold fg:ansicyan", "> ")]


def _send_turn(engine: Engine, fe: TerminalFrontend, text: str,
              is_bootstrap: bool = False) -> None:
    """The turn itself: clear cancel, begin/send/end, surface an error
    instead of raising through the caller. Shared by both front ends — the
    difference between them is only how the CALL is wrapped (see
    `_run_turn` vs. the TUI's `_worker`, R96f)."""
    fe.cancel_event.clear()
    fe.begin_turn()
    try:
        engine.send(text, fe, bootstrap=is_bootstrap)
    except BaseException as e:  # surface, don't kill the session
        fe.end_turn()
        print(f"\n{RED}✗ {e.__class__.__name__}: {e}{RESET}")
        print()
        return
    fe.end_turn()
    print()


def _run_turn(engine: Engine, fe: TerminalFrontend, text: str,
              is_bootstrap: bool = False) -> None:
    """Classic REPL only: run `_send_turn` in a worker so the MAIN thread can
    catch Ctrl+C (R17) — `input()`'s blocking read is what would otherwise
    eat the SIGINT.

    R96f: the TUI does NOT go through this. It used to (via this same
    function), paying for a thread plus a 10Hz join-poll on every turn for a
    KeyboardInterrupt handler that can never fire there: SIGINT is only ever
    delivered to the process's MAIN thread, and `_run_turn` was being called
    from the TUI's `_worker` thread, not it. prompt_toolkit also runs the
    terminal in raw mode, so ^C never becomes a signal in the TUI at all —
    cancellation there is `fe.cancel_event.set()`, wired through the Esc-Esc
    menu (`_resolve_cancel_menu`), entirely separate from this mechanism.
    """
    err: list[BaseException] = []

    def work():
        try:
            _send_turn(engine, fe, text, is_bootstrap)
        except BaseException as e:  # pragma: no cover — _send_turn doesn't raise
            err.append(e)

    t = threading.Thread(target=work, daemon=True)
    t.start()
    while t.is_alive():
        try:
            t.join(0.1)
        except KeyboardInterrupt:
            fe.cancel_event.set()
    if err:
        raise err[0]


# ── /model picker ─────────────────────────────────────────────────────────
# R297: how long `/model` waits, up front, for per-model health probes before
# building the menu anyway — long enough for a normal LAN/Ollama round trip,
# short enough that a dead host doesn't make the command itself feel hung.
# A module constant (not a literal inline) so a test can shrink it instead of
# actually waiting out the real deadline.
_MODEL_HEALTH_DEADLINE_S = 2.5
def _prompt_and_store_key(engine: Engine, env: str) -> None:
    """Offer to enter/store a missing key right after picking a model that
    needs one — instead of leaving the user with '(no key set)' and no way
    to fix it short of a separate `aurora key set` invocation. Same
    fetch-command-then-hidden-prompt flow as `aurora key set`.

    Uses `keystore._prompter`, NOT raw `getpass.getpass()`: the TUI routes
    secret prompts through `fe.ask_secret` (wired via `keystore.set_prompter`
    at startup) so they render through its own input line. Calling getpass
    directly reads from the real tty instead — invisible in the TUI's
    alternate screen, and it blocks the worker thread forever waiting for
    input nobody can see to give (this shipped as a real bug: /model looked
    like it hung on 'thinking' with no prompt ever shown)."""
    cmd = (engine.cfg.get("key_fetch") or {}).get(env)
    val = ""
    if cmd:
        print(f"fetch {env} by running:\n  {cmd}")
        if confirm("Run the fetch command?", default_yes=False):
            try:
                r = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE,
                                  text=True, errors="replace", timeout=120)
            except (OSError, subprocess.SubprocessError) as e:     # R658
                r = subprocess.CompletedProcess(cmd, 1, "")
                print(f"fetch failed: {e.__class__.__name__}")
            val = r.stdout.strip().splitlines()[-1].strip() if r.stdout.strip() else ""
            if not val:
                print("fetch produced no output — falling back to manual entry")
    if not val:
        val = keystore._prompter(f"{env} (input hidden, empty to skip): ").strip()
    if not val:
        print(f"· skipped — set it later with: aurora key set {env}")
        return
    # R201: a mistyped passphrase against an existing store is a refusal,
    # not a crash — and nothing was written, which is the part worth saying.
    try:
        where = keystore.store_key(env, val)
    except keystore.KeystoreError as e:
        print(f"{RED}not stored — {e}{RESET}")
        return
    print(f"{GREEN}stored {env} in {where}{RESET}")


def _pick_model(engine: Engine, fe: TerminalFrontend,
                on_pick=None) -> None:
    """R253: `on_pick` replaces the `engine.switch_model()` at the end — the
    picker runs identically, but the caller decides what "picked" means.
    The TUI passes one when `/model` is opened on the side channel while a
    turn is running: switching there would change the model *under* the
    in-flight turn (its next provider call would use the new one), so the
    payload is parked and applied when that turn ends. Everything before the
    switch — building the rows, the price refresh, the missing-key prompt —
    is unchanged either way, since none of it touches the running turn."""
    loaded = None

    from .providers import openai_compat
    from .providers.openai_compat import REMOTE_CONTEXT_LIMITS

    def _price(price_in: float | None, price_out: float | None) -> str:
        if price_in is None or price_out is None:
            return ""
        if price_in == 0 and price_out == 0:
            return "free"
        return f"${price_in:g}/${price_out:g} per M"

    def _info(ctx: int | None, size: int | None = None,
              price_in: float | None = None, price_out: float | None = None) -> str:
        parts = []
        if size:
            parts.append(f"{size / 1e9:.1f}GB")
        if ctx:
            parts.append(f"{ctx // 1000}k ctx")
        price = _price(price_in, price_out)
        if price:
            parts.append(price)
        return dim(" · ".join(parts)) if parts else ""

    # identity (`is`) isn't reliable here: switch_model() stores whatever dict
    # it was handed, which is rarely the SAME object as the matching entry in
    # engine.list_models() (a fresh copy parsed from config.yaml) — compare by
    # the (provider, model) pair instead.
    cur_key = (engine.current.get("provider"), engine.current.get("model"))
    # feature request, 2026-07-27: last-known request latency per model,
    # cached from the session log — a live per-entry probe would add real
    # latency/complexity to opening the picker itself, so this is read-only
    # and can be stale or simply absent for a model not used recently.
    latencies = sessions.last_latency_by_model()
    # R297: per-model reachability/existence. Unlike the price refresh below,
    # this can't be a pure background-then-relabel job: `update_menu_labels`
    # is a DOCUMENTED no-op on the classic (non-TUI) frontend — "the classic
    # REPL's select() already PRINTED its numbered list" — so a warning that
    # only ever arrives via relabel would never reach a classic-mode user at
    # all, defeating the point (a fast Enter on the TUI has the same gap).
    # Probed bounded + in parallel, before the menu is ever built, so the
    # common case (a reachable LAN/Ollama host answering in tens of ms) is
    # already known by the time the picker is shown. `_run_model_health`
    # caps the wait so a wedged host can't stall opening the picker past its
    # deadline; anything still unresolved when the deadline hits is picked
    # up by the straggler watcher below and reaches the TUI via relabel (the
    # classic frontend has already committed to printing without it, same as
    # a stale/no price today).
    health: dict[tuple[str, str], dict] = {}

    def _run_model_health(models, timeout: float) -> list[threading.Thread]:
        import time
        lock = threading.Lock()
        threads = []
        for m in models:
            provider = engine.probe_provider_for(m)
            fn = getattr(provider, "model_health", None) if provider else None
            if provider is not None and m.get("model") == "local":
                # re-read what each backend has loaded on every open, so the
                # "local → <model>" labels are never stale. Its own thread: it
                # must not wait for (or be lost to) the health probe below.
                th = threading.Thread(target=engine.refresh_live_name,
                                      args=(provider, m.get("provider")),
                                      name="model-live-name", daemon=True)
                th.start()
                threads.append(th)
            if not callable(fn):
                continue

            def work(m=m, fn=fn):
                h = fn(m.get("model"))
                if h is not None:
                    with lock:
                        health[(m.get("provider"), m.get("model"))] = h
            th = threading.Thread(target=work, name="model-health", daemon=True)
            th.start()
            threads.append(th)
        deadline = time.monotonic() + timeout
        for th in threads:
            remaining = deadline - time.monotonic()
            if remaining > 0:
                th.join(remaining)
        return [th for th in threads if th.is_alive()]

    def _build_entries() -> tuple[list[tuple[str, dict]], int]:
        """(entries, current_index) — the labelled rows, read fresh out of
        REMOTE_CONTEXT_LIMITS. Called a second time when the background price
        refresh below lands, so the open menu can be relabelled in place."""
        entries = []       # (label, payload)
        current_index = 0  # which entry is the active model — pre-highlighted
        # alphabetical picker: config models A→Z
        listed = sorted(engine.list_models(), key=lambda m: str(m.get("model", "")).lower())
        # R442: with two or more providers serving the same model name (typically several
        # `local` servers) a bare "local" row says nothing, so those rows read provider/model
        seen_names = collections.Counter(str(m.get("model", "")) for m in listed)
        for m in listed:
            name = m.get("model", "")
            where = f"{m.get('provider')}/" if seen_names[str(name)] > 1 else ""
            health_key = (m.get("provider"), name)
            is_openrouter = name != "local" and "openrouter" in str(m.get("provider", ""))
            remote = REMOTE_CONTEXT_LIMITS.get(name, {}) if is_openrouter else {}
            # a known-$0 OpenRouter model (e.g. a ":free" variant) is genuinely
            # free, not "paid, happens to cost nothing" — tag it [free] like
            # local, not [$]. Only an UNKNOWN price defaults to assuming paid.
            known_free = (remote.get("price_in_per_mtok") == 0
                         and remote.get("price_out_per_mtok") == 0)
            paid = is_openrouter and not known_free
            tag = f"{YELLOW}[$]{RESET}" if paid else f"{GREEN}[free]{RESET}"
            if is_openrouter:
                info = _info(remote.get("context_size"),
                            price_in=remote.get("price_in_per_mtok"),
                            price_out=remote.get("price_out_per_mtok"))
            else:
                info = ""
            latency = latencies.get(name)
            if latency is not None:
                shown = f"{latency * 1000:.0f}ms" if latency < 1 else f"{latency:.1f}s"
                info = f"{info} · {shown}" if info else shown
            if name == "local":  # show what "local" actually is
                live = loaded
                if not live:
                    # R170j: nonblocking — a direct provider.live_model_name()
                    # call here is a live /props probe that can wait out its own
                    # 4s timeout against a dead local server, freezing picker
                    # construction before the menu even renders. Serves cache
                    # (or None the first time) and refreshes in the background.
                    provider = engine.probe_provider_for(m)
                    live = engine._live_model_name_nonblocking(
                        provider, m.get("provider"))
                if live:
                    name = f"local {DIM}→ {live}{RESET}"
            is_current = (m.get("provider"), m.get("model")) == cur_key
            # R455 (#24): "current" in words: a green ✔ next to "⚠ unreachable" read as
            # two opposite statuses (✔ means "ready" in the header)
            mark = f"  {BOLD}(current){RESET}" if is_current else ""
            no_key = (f"  {RED}(no key set){RESET}"
                      if not engine.has_key(m.get("provider")) else "")
            # R297: a config entry can name a model that was never actually
            # `ollama pull`ed (or a LAN backend that's simply down) — flag it
            # loudly rather than let the user find out by having the pick
            # fail mid-turn. `health` is absent (not yet probed) or None
            # (nothing to check for this provider, e.g. a remote paid API)
            # for most entries — only an explicit {"ok": False} warns.
            bad = health.get(health_key)
            why = None if bad is not None and bad.get("ok") else \
                (getattr(engine, "unusable_models", {}) or {}).get(health_key)   # R580
            warn = (f"  {RED}⚠ {why or bad.get('detail') or 'unavailable'}{RESET}"
                    if why or (bad is not None and not bad.get("ok")) else "")
            if is_current:
                current_index = len(entries)
            entries.append((f"{where}{name}{mark}  {tag} {info}{no_key}{warn}", m))
        return entries, current_index

    # Bounded total (parallel, not per-model) — stragglers picked up below.
    _stragglers = _run_model_health(engine.list_models(),
                                    timeout=_MODEL_HEALTH_DEADLINE_S)

    entries, current_index = _build_entries()
    # R251: an EMPTY picker is not a picker. `/model remove` of the last entry
    # (R81) — and a `models: []` config — leave nothing to choose from, and a
    # zero-option menu cannot be answered: in the TUI an arrow key divides by
    # `len(options)` and Enter indexes it, so the menu is unresolvable and the
    # worker thread blocks on `select_menu()`'s queue for the rest of the
    # session (the deadlock shape `open_nano` documents). `engine.send` already
    # has the right words for this state; say them here instead of opening it.
    if not entries:
        print(f"{YELLOW}· no models configured — /model add <url> to add "
              f"one{RESET}")
        return
    prompt = "Select model"
    # R341: a last row to add a model without leaving the picker. Not offered
    # for a deferred pick (on_pick): adding switches the model at once, which
    # must not happen under a running turn.
    add_row = [] if on_pick is not None else [("add", f"{CYAN}+ add a model…{RESET}"
                                               f"  {dim('OpenRouter URL or org/model')}")]
    options = [(str(i), label) for i, (label, _) in enumerate(entries, 1)] + add_row

    # feature request, 2026-08-03: the picker's prices used to be whatever was
    # last written to remote_context_limits.json (by `/model add` or the
    # `refresh_model_prices` tool), so a price OpenRouter changed since then
    # was shown, and charged against, as if current. Re-pull the catalog while
    # the menu is up — off-thread, because a 10s catalog timeout must not sit
    # between typing `/model` and seeing it — and relabel the rows in place if
    # the answer arrives before the user picks. TTL-gated inside
    # refresh_prices_in_background, so repeatedly opening `/model` doesn't
    # repeatedly hit the network.
    def _relabel():
        fresh, _ = _build_entries()
        fe.update_menu_labels(
            prompt, [(str(i), label) for i, (label, _) in enumerate(fresh, 1)]
            + add_row)

    openai_compat.refresh_prices_in_background(
        # same "is this an OpenRouter model" test the labels use above, not
        # `provider == "openrouter"`: a config that names the provider e.g.
        # `openrouter-free` shows a price in the picker, so it must be one of
        # the models that price gets refreshed for.
        [m.get("model") for _, m in entries
         if m.get("model") != "local"
         and "openrouter" in str(m.get("provider", ""))], on_done=_relabel)

    # R297: the bounded probe above already covers the common case (the
    # entries built into `options` reflect it), but a host that was still
    # unreachable-or-slow past the 2.5s deadline left its thread running —
    # relabel once those actually land, same shape as the price refresh
    # (TUI only; the classic frontend already committed to its printed list).
    if _stragglers:
        def _await_stragglers():
            try:
                for th in _stragglers:
                    th.join()
                _relabel()
            except Exception:
                pass   # background chore — must never take the session down
        threading.Thread(target=_await_stragglers, name="model-health-late",
                         daemon=True).start()

    chosen = select(prompt, options, default_index=current_index)
    if chosen is None:   # TUI: menu dismissed (e.g. a second click on the
        # status bar's model name) — no change. R455 (#33): say so, or the
        # echoed `> /model` sits in the transcript with no result under it.
        print(dim("· cancelled — model unchanged"))
        return
    if chosen == "add":
        raw = input(f"{YELLOW}OpenRouter model URL or org/model:{RESET} ").strip()
        if raw:
            _add_model_cmd(engine, raw)
        return
    idx = int(chosen) - 1
    _, payload = entries[idx]
    # R580: a model that cannot work here is not picked — say why and keep the current one
    pk = (payload.get("provider"), payload.get("model"))
    bad = health.get(pk)
    why = ("" if bad is not None and bad.get("ok")        # a live answer beats the startup check
           else (getattr(engine, "unusable_models", {}) or {}).get(pk)
           or ((bad.get("detail") or "unavailable") if bad is not None else ""))
    if why:
        keep = engine.current.get("model") or "no model"
        print(f"{YELLOW}· {payload.get('model')} can't be used here: {why} — keeping {keep}{RESET}")
        return

    pkey = payload.get("provider")
    if not engine.has_key(pkey):
        env = engine.cfg["providers"].get(pkey, {}).get("api_key_env")
        if env:
            _prompt_and_store_key(engine, env)
            engine.forget_key_check(pkey)   # pick up the freshly-stored key
            if not engine.has_key(pkey):
                # no key entered — stay on whatever model was active
                print(f"{YELLOW}· no key stored — keeping "
                      f"'{engine.current.get('model')}'{RESET}")
                return
    if on_pick is not None:       # R253 — deferred switch, see the docstring
        on_pick(payload)
        return
    engine.switch_model(payload)
    print(f"{GREEN}→ {payload.get('model')}{RESET}")


# ── /model add (R80) ───────────────────────────────────────────────────────
_OPENROUTER_URL_RE = re.compile(r"^https?://openrouter\.ai/(?:models/)?", re.IGNORECASE)


def _parse_openrouter_model(arg: str) -> str | None:
    """An OpenRouter model page URL (https://openrouter.ai/<org>/<model>) or
    a bare '<org>/<model>' id → the model id, or None when it's neither."""
    model_id = _OPENROUTER_URL_RE.sub("", arg.strip()).strip("/")
    if not model_id or "/" not in model_id or any(c.isspace() for c in model_id):
        return None
    return model_id


def _try_cmd(engine: Engine, fe: TerminalFrontend, arg: str) -> None:
    """R342: `/try <task>` — the turn runs in a sandbox worktree; afterwards
    show the diff and ask: apply it to the real tree, keep the sandbox, or
    discard."""
    from . import trybox
    if not arg.strip():
        print("· usage: /try <task> — runs in a throwaway git worktree")
        return
    try:
        sb = trybox.create(".")
    except trybox.TryError as e:
        print(f"{RED}✗ {e}{RESET}")
        return
    print(dim(f"· sandbox: {sb.path}"))
    task = (f"{arg.strip()}\n\n[You are working in an isolated copy of the repository at "
            f"{sb.cwd}. Use relative paths; changes elsewhere are not part of "
            "this trial.]")
    try:
        trybox.run_in(sb, lambda: _send_turn(engine, fe, task))
        patch = trybox.diff(sb)
    except Exception as e:
        print(f"{RED}✗ {e}{RESET} — sandbox kept at {sb.path}")
        return
    if not patch.strip():
        print("· the trial changed nothing — sandbox removed")
        trybox.discard(sb)
        return
    print(colour_diff(patch if len(patch) < 20000 else
                      trybox.diff(sb, stat_only=True)))
    choice = select("Apply this trial to your working tree?", [
        ("apply", "Apply — copy these changes into the real tree"),
        ("discard", "Discard — delete the sandbox"),
        ("keep", "Keep the sandbox for now (cd there, or /try again)"),
    ], eof_key="keep")
    try:
        if choice == "apply":
            print(f"· {trybox.apply(sb)}")
        elif choice == "discard":
            trybox.discard(sb)
            print("· discarded")
        else:
            print(f"· kept: {sb.path}")
    except trybox.TryError as e:
        print(f"{RED}✗ {e}{RESET}")


def _budget_cmd(engine: Engine, arg: str) -> None:
    """R340: `/budget` shows; `/budget 2` caps this session at $2;
    `/budget day 5` caps each day at $5 (persisted); `/budget off` and
    `/budget day off` clear them."""
    words = arg.split()

    def usd(w: str) -> float:
        # R600: the web page's rule (R518): a number of dollars from 0 to 10,000. `nan` read as no limit, `inf`
        # as "of $inf", and `-5` turned the cap off without saying so; `$5` was refused though it is how people write it.
        if w.lower() == "off":
            return 0.0
        v = float(w.removeprefix("$"))
        if not 0 <= v <= 10_000:        # NaN fails this too
            raise ValueError
        return v
    try:
        if words and words[0].lower() == "day" and len(words) == 2:
            engine.set_daily_budget(usd(words[1]))
        elif len(words) == 1:
            engine.set_session_budget(usd(words[0]))
        elif words:
            raise ValueError
    except ValueError:
        print("· usage: /budget [<usd>|off] | /budget day <usd>|off  (dollars from 0 to 10000; 0 or off = no limit)")
        return

    def line(label, spent, cap):
        return (f"· {label}: ${spent:.2f} of ${cap:.2f}" if cap > 0
                else f"· {label}: ${spent:.2f} (no limit)")
    print(line("this session", engine._cost, engine.session_budget))
    print(line("today", engine.spent_today(), engine.daily_budget))
    if not (engine.session_budget or engine.daily_budget):
        print(dim("· nothing is capped — OpenRouter spend is unlimited until you "
                  "set one (free/local models cost $0)"))


def _add_model_cmd(engine: Engine, arg: str) -> None:
    """`/model add <url-or-id>` (R80): append the model to config.yaml under
    the `openrouter` provider and switch to it. If OPENROUTER_API_KEY isn't
    stored yet, offer to enter it first (same flow as picking a keyless
    entry in the picker)."""
    model_id = _parse_openrouter_model(arg)
    if model_id is None:
        print("· usage: /model add https://openrouter.ai/<org>/<model>  "
              "(or the bare <org>/<model> id)")
        return
    pcfg = engine.cfg["providers"].get("openrouter")
    if not pcfg:
        print("· no `openrouter` provider in config.yaml — add one first "
              "(see config.yaml.example)")
        return
    # validate against OpenRouter's catalog FIRST — a typo'd model id must
    # fail here, not on the first send. The same lookup supplies the
    # ctx/pricing/description for the footer gauge + $ badge (R71/R73).
    from .providers.openai_compat import (
        fetch_openrouter_model_info,
        save_remote_model_info,
    )
    info, catalog_ok = fetch_openrouter_model_info(model_id)
    if catalog_ok and info is None:
        print(f"{RED}✗ {model_id} not found on OpenRouter — check the "
              f"URL/id (https://openrouter.ai/models){RESET}")
        return
    env = pcfg.get("api_key_env")
    if env and not engine.has_key("openrouter"):
        _prompt_and_store_key(engine, env)
        engine.forget_key_check("openrouter")
    from . import modelcfg
    try:
        entry, created = engine.add_model(model_id)
    except modelcfg.EditError as e:          # R423: a layout the text editor refuses to touch
        print(f"· {e}")
        return
    print(f"· added {model_id} to config.yaml" if created
          else f"· {model_id} is already configured")
    if info and any(info.get(k) for k in
                    ("context_size", "price_in_per_mtok", "price_out_per_mtok")):
        save_remote_model_info(model_id, info)
        ctx = info.get("context_size")
        pi, po = info.get("price_in_per_mtok"), info.get("price_out_per_mtok")
        bits = []
        if ctx:
            bits.append(f"ctx {int(ctx) // 1000}k")
        if pi is not None and po is not None:
            bits.append(f"${pi:g}/${po:g} per M (listed price)")
        print(dim(f"  {' · '.join(bits)}"))
    elif not catalog_ok:
        print(dim("  couldn't reach the OpenRouter catalog — model added "
                  "unverified; ctx/pricing unknown (add them to "
                  "remote_context_limits.json by hand)"))
    if engine.has_key("openrouter"):
        engine.switch_model(entry)
        print(f"{GREEN}→ {model_id}{RESET}")
    else:
        print(f"{YELLOW}· no key stored — added but not selected; set it "
              f"with: aurora key set {env}{RESET}")


def _remove_model_cmd(engine: Engine, arg: str) -> None:
    """`/model remove <url-or-name>` (R81): drop a model from config.yaml.
    Accepts the OpenRouter page URL or the exact configured model name (any
    provider — `local` included). Removing the current model falls back to
    the first remaining model with a usable key."""
    model_id = _OPENROUTER_URL_RE.sub("", arg.strip()).strip("/")
    if not model_id or any(c.isspace() for c in model_id):
        print("· usage: /model remove <https://openrouter.ai/<org>/<model> "
              "| model name>")
        return
    from . import modelcfg
    try:
        removed, new_current = engine.remove_model(model_id)
    except modelcfg.EditError as e:          # R423
        print(f"· {e}")
        return
    if not removed:
        print(f"· {model_id} is not in config.yaml — /model lists what is")
        return
    print(f"· removed {model_id} from config.yaml"
          + (f" ({removed} entries)" if removed > 1 else ""))
    if new_current is None:
        return
    if new_current:
        print(f"{GREEN}→ {new_current.get('model')}{RESET}")
    else:
        print(f"{YELLOW}· no models left in config.yaml — add one with "
              f"/model add <url>{RESET}")


COMMAND_INFO = {
    "model":     "model picker — OpenRouter $ · local free · add/remove <url>",
    "status":    "is the current model's backend up and ready?",
    "thinking":  "live dim reasoning stream [on|off] (persisted)",
    "markdown":  "pretty rendering vs raw text [on|off] (persisted)",
    "compact":   "summarize-and-continue (frees context)",
    "clear":     "start fresh — history cleared",
    "reset":     "clear history + system prompt; offers /bootstrap",
    "copy":      "copy: last reply · N · turn · full · all · bash · last",
    "redact":    "secret detection on|off · allowlist [clear] (persisted)",
    "cost":      "per-model token + $ breakdown across every session on this machine",
    "context":   "cost tree — this session as turns, tokens, tools and $",
    "cache":     "prompt caching on|off — the cache marker on a long system prompt",
    "autocompact": "silently fold older history near the context limit on|off",
    "fallback":  "retry a failed turn on the next configured model on|off (persisted)",
    "try":       "<task> — run it in a throwaway git worktree, then apply or discard the diff",
    "budget": "[$] [day $] — spend caps: stop a turn at this session / daily USD limit",
    "plan": "on|off — read-only exploration: gated tools are refused so the model writes a plan first",
    "auto-approve": "on|off — skip the approval prompt for every gated tool "
                    "call (denylist + secrets still apply, not persisted)",
    "allowlist": "show the approval allowlist · audit/prune stale rules",
    "denylist":  "show tool calls always denied by policy",
    "rewind":    "restore the working tree to a pre-mutation checkpoint",
    "undo":      "revert just the last mutation, not the whole tree (see /rewind)",
    "diff":      "show what the last turn actually changed (vs its pre-mutation checkpoint)",
    "commit":    "stage + draft a commit message from the diff + commit (optional message)",
    "resume":    "pick a past session to continue",
    "search":    "search every session log for text (add a number to resume that hit)",
    "sessions":  "list past session ids, last-active time, and first task",
    "export":    "dump this (or a past, by id) conversation as markdown",
    "skills":    "list installed skills",
    "extensions": "list loaded extension tools + how to add one",
    "bootstrap": "run the saved bootstrap prompt (set/show/clear)",
    "multiline": "multiline mode [on|off]: Enter newline, Alt+Enter submit (persisted)",
    "nano":      "open a text file (.txt/.md/.json/.yml/.yaml/.xml/.sh, up to 1MB) "
                 "in the built-in editor (TUI only)",
    "help":      "all commands and keys",
    "quit":      "quit aurora immediately (no confirmation; /exit works too)",
    "exit":      "quit aurora immediately (alias of /quit)",
}
COMMANDS = list(COMMAND_INFO)

# R253: the commands `_handle_command` can run on the TUI's side channel —
# concurrently with whatever the main worker is mid-turn on — instead of
# queueing behind it. Membership is not "feels quick", it is three hard
# properties, all of which have to hold:
#   1. It mutates no Engine/session state the worker thread owns. ARCHITECTURE
#      §6's whole no-lock design rests on `engine.messages`/`session` having a
#      single writer; anything that writes them stays on `_inbox`.
#   2. It never prompts — no `ask()`, `select_menu()`, `confirm()`, `input()`.
#      Those write single slots (`_question`, `_menu_options`) and block on one
#      `_answers` queue, so two threads in there corrupt both (the R142a shape).
#      `/model` is the deliberate exception and does NOT live here: it is
#      routed separately, under the input-line lock, and defers its switch.
#   3. It touches no `_bash_cwd`/scrollback state the side channel already
#      refuses to race (R245).
# Read-only against the filesystem is NOT a criterion — `/export` writes a
# file and qualifies; it writes a fresh transcript, not shared session state.
SIDE_SAFE_COMMANDS = frozenset({
    "status", "cost", "context", "diff", "skills", "extensions",
    "allowlist", "denylist", "plan", "auto-approve", "budget", "copy", "export",
    "help", "sessions",
})


# R348: settings flipped by `on|off` (or just shown, with no argument). They set
# a flag the next request reads and never touch history, so they apply
# instantly mid-turn instead of queueing behind the thing they configure.
# `/thinking` and `/markdown` are display-only toggles.
LIVE_TOGGLES = frozenset({"fallback", "multiline", "redact", "cache", "autocompact"})
LIVE_DISPLAY_TOGGLES = frozenset({"thinking", "markdown"})


# R453 (#12): the five copy commands became one, `/copy <what>`. The old
# names still work but are no longer listed (help, completion, manual).
COPY_ALIASES = {"copy-last": "last", "copy-turn": "full",
                "copy-response": "", "copy-all": "all"}
COPY_USAGE = "· usage: /copy [N | turn | full | all | bash | last]"


def _resolve_copy_alias(cmd: str, arg: str) -> tuple[str, str]:
    if cmd in COPY_ALIASES:
        return "copy", (COPY_ALIASES[cmd] + " " + arg).strip()
    return cmd, arg


def side_safe_command(line: str) -> bool:
    """Is this `/…` line safe to run on the side channel (R253)?

    `/<anything> help` (and its `man` alias) is safe for EVERY command, not
    just the ones above: that branch is checked before the dispatch chain in
    `_handle_command` and only ever prints `man.command_man` text — so
    `/rewind help` reads the manual without arming the command itself."""
    cmd, _, arg = line[1:].partition(" ")
    cmd, arg = cmd.strip().lower(), arg.strip().lower()
    cmd, arg = _resolve_copy_alias(cmd, arg)
    if arg in ("help", "man") and cmd in COMMAND_INFO:
        return True
    if cmd in LIVE_DISPLAY_TOGGLES:
        return True
    if cmd in LIVE_TOGGLES:
        return arg in ("", "on", "off")
    return cmd in SIDE_SAFE_COMMANDS


class SlashCompleter(Completer):
    """Autocomplete for /commands (built-ins + installed skills). Only fires
    on a leading '/', so normal prose never pops a menu. Each entry carries
    a short description rendered beside the name in the menu."""

    def __init__(self, config_base: str | None):
        self.config_base = config_base
        self._skills_stamp: tuple | None = None
        self._skills: dict[str, str] = {}

    def _skill_entries(self) -> dict[str, str]:
        """name -> blurb for the installed skills, cached against the skills
        dirs' mtimes (R96a).

        This is on the per-keystroke path — the TUI wires the completer with
        `complete_while_typing=True`, and prompt_toolkit's default
        `get_completions_async` just iterates `get_completions` inline, so it
        runs on the event-loop thread. Walking the dirs and opening every
        skill there put blocking filesystem I/O directly into keystroke
        latency; `skills.dir_stamp()` costs two `stat()` calls and still
        catches a skill being added or removed.
        """
        stamp = skills.dir_stamp(self.config_base)
        if stamp != self._skills_stamp:
            self._skills = {
                name: (skills._blurb(path) or "installed skill")
                for name, path in skills.discover(self.config_base).items()}
            self._skills_stamp = stamp
        return self._skills

    def get_completions(self, document, complete_event):
        text = document.text_before_cursor
        empty = text == ""   # explicit open (e.g. a status-bar click) with
        # nothing typed yet — list every command with the leading "/"
        # baked into the completion text itself, since there's no "/" in
        # the buffer to anchor a partial-prefix replace against.
        if not empty and (not text.startswith("/") or " " in text):
            return
        prefix = "" if empty else text[1:]
        entries = dict(COMMAND_INFO)
        for name, blurb in self._skill_entries().items():
            entries.setdefault(name, blurb)
        ordered = sorted(entries.items(), key=lambda kv: kv[0].lower())
        # R318: prefix hits first, then names that merely CONTAIN the typed
        # text (`/ert` offers `qwertyuio`), so the old top choice stays on top
        hits = ([kv for kv in ordered if kv[0].startswith(prefix)]
                + [kv for kv in ordered
                   if prefix and not kv[0].startswith(prefix)
                   and prefix.lower() in kv[0].lower()])
        for name, info in hits:
            if empty:
                yield Completion(f"/{name}", start_position=0,
                                 display=f"/{name}", display_meta=info)
            else:
                yield Completion(name, start_position=-len(prefix),
                                 display_meta=info)


# ── /bootstrap ────────────────────────────────────────────────────────────
def _bootstrap_run_choice(url: str | None) -> str:
    """"run"/"download"/"skip" — a plain yes/no when the prompt is a local
    file/paste, or a 3-way choice when it's URL-sourced (we already have a
    cached copy from last time, so re-fetching on every startup shouldn't be
    silently assumed either way)."""
    if url:
        return select("Run the bootstrap prompt?", [
            ("run", "Run the cached version"),
            ("download", f"Re-download from {url} and run"),
            ("skip", "Skip"),
        ], default_index=0)
    return "run" if confirm("Run the bootstrap prompt?") else "skip"


def _run_bootstrap(engine: Engine, fe: TerminalFrontend, redownload: bool = False,
                   sync: bool = False) -> None:
    """`sync=True` (the TUI, R96f) calls `_send_turn` directly — it's already
    on a background thread with its own cancellation (Esc-Esc), so the
    classic REPL's Ctrl+C thread wrapper (`_run_turn`) would be pure
    overhead. `sync=False` (classic REPL, the default) is unchanged."""
    if redownload:
        print(dim("· re-downloading bootstrap prompt..."))

        def _confirm_refresh(old_text: str, new_text: str) -> bool:
            # R171/S3: this prompt is about to be sent as a tool-enabled
            # turn — show what actually changed before it's persisted (and
            # before any of it can run), rather than silently trusting
            # whatever came back over the wire.
            print(dim(f"· fetched content differs from the cached copy "
                      f"({len(old_text)} → {len(new_text)} chars):"))
            print(visible(new_text))               # R699: all of it, nothing hidden
            return confirm("Use this fetched version?")

        try:
            refreshed = bootstrap.refresh_from_source(
                ".", confirm=_confirm_refresh)
        except Exception as e:
            print(f"· download failed: {e} — using cached version")
        else:
            if refreshed:
                print(dim(f"· updated → {refreshed[1]}"))
            else:
                print(dim("· keeping cached version"))
    text, source = bootstrap.load(".")
    if not text:
        print("· no bootstrap prompt saved — /bootstrap set")
        return
    if bootstrap.needs_trust("."):
        # R286: a project prompt comes with the repo in cwd — possibly
        # someone else's. Show ALL of it (not a 70-char first line) and
        # default to NO; approval is remembered for this exact content.
        print(f"{YELLOW}· this project's bootstrap prompt [{source}] has not "
              f"been approved on this machine (or changed since). It runs "
              f"as a tool-enabled turn:{RESET}")
        print(visible(text))                       # R699: all of it, nothing hidden
        if not confirm("Trust and run this project bootstrap prompt?",
                       default_yes=False):
            print("· skipped — not trusted")
            return
        bootstrap.trust(".")
    print(dim(f"· running bootstrap [{source}]"))
    engine.session.log("bootstrap", source=source, chars=len(text))
    if sync:
        _send_turn(engine, fe, text, is_bootstrap=True)
    else:
        _run_turn(engine, fe, text, is_bootstrap=True)


def _bootstrap_cmd(engine: Engine, fe: TerminalFrontend, arg: str) -> None:
    tokens = arg.split()
    sub = tokens[0].lower() if tokens else ""
    project = "project" in (t.lower() for t in tokens[1:])
    path_arg = next((t for t in tokens[1:] if t.lower() != "project"), "")

    if sub in ("", "run"):
        _run_bootstrap(engine, fe)
    elif sub == "show":
        text, source = bootstrap.load(".")
        url = bootstrap.source_url(".")
        origin = f" — from {url}" if url else ""
        print(f"· bootstrap [{source}]{origin}:\n\n{text}" if text
              else "· no bootstrap prompt saved — /bootstrap set")
    elif sub == "set":
        # a URL downloads and caches its content (the URL itself is
        # remembered so startup can offer "re-download" vs "run cached"); a
        # file path (as argument or pasted) saves that file's contents
        # (snapshot at set-time); otherwise paste lines, end with a lone
        # '.' (or Ctrl+D)
        url = None
        if path_arg and bootstrap.is_url(path_arg):
            print(dim(f"· downloading {path_arg} ..."))
            try:
                text = bootstrap.fetch_url(path_arg)
            except Exception as e:
                print(f"· download failed: {e}")
                return
            # R171/S3: the FIRST download of a URL has no integrity check at
            # all (no pinning/hash, follow_redirects=True) and this content
            # later gets offered as a tool-enabled turn at every startup —
            # show it before it's saved so a compromised URL or a redirect
            # attack doesn't get a free pass on the one tap that matters.
            print(dim(f"· fetched {len(text)} chars:"))
            print(visible(text))                   # R699
            if not confirm("Save and use this bootstrap prompt?"):
                print("· discarded — nothing saved")
                return
            src, url = path_arg, path_arg
        elif path_arg:
            text, src = bootstrap.from_input(path_arg)
            if src is None:
                print(f"· no such file: {path_arg}")
                return
        else:
            print(dim("paste the bootstrap prompt (or a file path/URL) — "
                      "end with a lone '.' line:"))
            lines = []
            while True:
                try:
                    line = input()
                except EOFError:
                    break
                if line.strip() == ".":
                    break
                lines.append(line)
            pasted = "\n".join(lines)
            if bootstrap.is_url(pasted):
                print(dim(f"· downloading {pasted} ..."))
                try:
                    text = bootstrap.fetch_url(pasted)
                except Exception as e:
                    print(f"· download failed: {e}")
                    return
                print(dim(f"· fetched {len(text)} chars:"))
                print(visible(text))               # R699
                if not confirm("Save and use this bootstrap prompt?"):
                    print("· discarded — nothing saved")
                    return
                src, url = pasted, pasted
            else:
                text, src = bootstrap.from_input(pasted)
        if src:
            print(dim(f"· loaded contents of {src}"))
        if not text.strip():
            print("· empty — nothing saved")
            return
        p = bootstrap.save(text, project=project, cwd=".", source_url=url)
        print(f"· bootstrap saved → {p}")
    elif sub == "clear":
        p = bootstrap.clear(project=project, cwd=".")
        print(f"· removed {p}" if p else "· nothing to remove")
    else:
        print("· usage: /bootstrap [run|show|set [<file>|<url>] [project]|clear [project]]")


# ── /rewind (R47) ─────────────────────────────────────────────────────────
_COMMIT_DIFF_PREVIEW_CAP = 4000


def _commit_cmd(engine: Engine, fe: TerminalFrontend, arg: str) -> None:
    """/commit [message] (R101): stage relevant changes, draft (or use the
    given) commit message from the staged diff, show it, confirm, commit.
    Operates on the REAL project .git — never rewind.py's shadow repo."""
    cwd = "."
    if not gitcommit.is_repo(cwd):
        print("· not a git repository")
        return
    diff = gitcommit.staged_diff(cwd)
    if not diff.strip():
        pending = gitcommit.unstaged_summary(cwd)
        if not pending.strip():
            print("· nothing to commit — working tree clean")
            return
        print("· nothing staged. Unstaged/untracked changes:")
        print(dim(pending.rstrip()))
        if not confirm("Stage all changes and commit?", default_yes=False):
            print("· cancelled — stage what you want with `git add` first")
            return
        try:
            gitcommit.stage_all(cwd)
        except gitcommit.GitError as e:
            # R230: staging is the only mutating step here, and it can fail
            # for ordinary reasons (a stale index.lock from a crashed git).
            # It used to raise `CalledProcessError` out of the slash command.
            print(f"· {e}")
            return
        diff = gitcommit.staged_diff(cwd)
        if not diff.strip():
            print("· nothing to commit")
            return
    shown = diff[:_COMMIT_DIFF_PREVIEW_CAP]
    if len(diff) > _COMMIT_DIFF_PREVIEW_CAP:
        shown += "\n… (truncated)"
    print(colour_diff(shown))

    message = arg.strip()
    draft_diff = diff
    if not message and getattr(engine, "redact_secrets", False):
        # R284: the staged diff goes to the provider to draft the message —
        # new content off disk, the same R58 gate every other path to the
        # model passes (prompt, tool output, quick_ask per R254g). Scanned
        # as SENT: the draft only ever sees the first _DRAFT_DIFF_CAP chars.
        from . import secrets as secretscan, turncore
        sent = diff[:gitcommit._DRAFT_DIFF_CAP]
        try:
            matches = secretscan.scan(sent, engine.secret_allowlist)
        except turncore.CoreUnavailable as e:      # R707
            print(f"· not sending the diff to the model, it could not be checked for secrets: {e}")
            matches, draft_diff = [], None
        if matches:
            decision = engine._secret_challenge(fe, "commit diff", matches,
                                                source_text=sent)
            if decision == "stop":
                print("· not sending the diff to the model — type the "
                      "message yourself (Edit)")
                draft_diff = None
            elif decision == "redact":
                draft_diff = secretscan.redact(sent, matches)
    if not message and draft_diff is not None:
        print(dim("· drafting a commit message…"))
        try:
            message = gitcommit.draft_message(engine, draft_diff,
                                              gitcommit.recent_log(cwd))
        except Exception as e:
            print(f"· draft failed: {e} — enter a message yourself")

    while True:
        # R599: every line of the message is shown indented (a drafted body used to start at column 0)
        print(f"\n{BOLD}commit message:{RESET}\n"
              + "\n".join("  " + ln for ln in (message or "(empty)").split("\n")))
        choice = select("Commit with this message?", [
            ("y", "Yes, commit"),
            ("e", "Edit the summary line"),
            ("b", "Edit the body (several lines)"),
            ("n", "Cancel — leave changes staged"),
        ])
        if choice == "y":
            if not message.strip():
                print("· refusing an empty commit message")
                continue
            print(f"· {gitcommit.commit(message, cwd)}")
            return
        if choice == "e":
            edited = input("new summary line: ").strip()
            if edited:
                message = gitcommit.with_summary(message, edited)
            continue
        if choice == "b":
            print(dim("· type the body a line at a time; a line with only . ends it "
                      "(an empty body removes it)"))
            body: list[str] = []
            while (ln := input("body: ")) != ".":
                body.append(ln.rstrip())
            message = gitcommit.with_body(message, "\n".join(body))
            continue
        print("· cancelled — changes remain staged")
        return


def _extension_tool_specs() -> list[dict]:
    """R119/R121: the tool specs that came from extensions specifically —
    `tools.specs()` also folds in the built-ins, which aren't an extension,
    so those are named out explicitly rather than assuming "everything past
    the built-ins" is extension-provided. Shared by `/extensions` and the
    startup banner so the two can never disagree about what's loaded.

    R157: `web_search`/`web_fetch` are deliberately NOT excluded any more.
    They now come from `extensions_bundled/web_extension.py`, so `/extensions`
    listing them is correct — it reports what is actually loaded, and a
    bundled extension is still an extension (the MCP tools have always shown
    up here the same way)."""
    non_ext_names = {s["name"] for s in tools.SPEC}
    return [s for s in tools.specs() if s["name"] not in non_ext_names]


def _diff_cmd(engine: Engine) -> None:
    """/diff: what did the LAST turn actually change? Diffs the working tree
    against the checkpoint HEAD captured right before that turn ran
    (`engine.last_turn_diff_base`) — the shadow repo already has both
    endpoints (R47's per-mutation checkpoints), so this is the read-only
    other half of the approval gate: you approved N writes, here's what they
    did. Operates on rewind.py's shadow repo, never the project's real .git
    (that's /commit's job)."""
    if engine.last_turn_diff_base is None and not rewind.entries():
        print("· no checkpoints yet — one is taken before every approved "
              "write/edit/command; run a turn that mutates something first")
        return
    diff = rewind.diff_since(engine.last_turn_diff_base)
    if diff.startswith("[diff error:"):
        print(f"· {diff}")
        return
    if not diff.strip():
        print("· no changes since the last turn started")
        return
    print(colour_diff(diff))


def _rewind_cmd(arg: str) -> None:
    """List checkpoints (snapshots taken before every approved mutation) and
    restore one — `/rewind <id>` skips the picker. Restoring resets tracked
    files and deletes files created since; the pre-rewind state is itself
    checkpointed, so a rewind can be undone."""
    if arg:
        print(f"· {rewind.restore(arg)}")
        return
    rows = rewind.entries()
    if not rows:
        print("· no checkpoints yet — one is taken before every approved "
              "write/edit/command")
        return
    for i, r in enumerate(rows, 1):
        print(f"  {i}. {r['id']}  {r['age']:>8}  {r['label']}")
    raw = input("restore # (empty cancels): ").strip()
    if not raw:
        return
    if raw.isdecimal() and 1 <= int(raw) <= len(rows):
        target = rows[int(raw) - 1]
        if confirm(f"Restore {target['id']}? Files changed since will be lost "
                   f"(a pre-rewind checkpoint is kept).", default_yes=False):
            print(f"· {rewind.restore(target['id'])}")
    else:
        print("· no such checkpoint")


def _undo_cmd() -> None:
    """/undo: revert just the LAST mutation. ALWAYS previews the affected
    paths before asking, and always NAMES them (never a generic "undo the
    last mutation?") — a real incident (twice, in one session) showed why:
    a mutation whose target was outside the checkpointed tree
    (`rewind.covers()`'s documented gap — an absolute path elsewhere on
    disk) left nothing in the whole-tree checkpoint to undo for it, and
    `undo()` used to fall back to reverting an OLDER, unrelated,
    already-sealed mutation instead — silently, with a confirm that named
    no files. R181's per-file snapshot (`rewind.snapshot_before_write`)
    closed the actual gap — write_file/edit_file/apply_patch are tracked
    regardless of location now — and `undo_preview()` dropped the
    unrelated-history fallback entirely (see its docstring for why it
    could never be correct). The filename is still always shown up front:
    naming it is what lets a user catch "that's not the file I meant"
    before confirming, not after. Feedback: naming the file wasn't quite
    enough either — showing the actual DIFF alongside it (via
    `rewind.undo_diff`) is what lets it be judged at a glance instead of
    just trusted."""
    kind, paths = rewind.undo_preview()
    if kind in ("none", "error"):
        print(f"· {rewind.undo()}")   # reuses undo()'s own wording for both
        return
    diff = rewind.undo_diff()
    if diff.strip():
        print(colour_diff(diff))
    if kind == "file":
        prompt = f"Undo will revert {paths[0]}. Proceed?"
    else:
        shown = ", ".join(paths[:8]) + (f" (+{len(paths) - 8} more)" if len(paths) > 8 else "")
        prompt = f"Undo will revert: {shown}. Proceed?"
    if confirm(prompt, default_yes=False):
        print(f"· {rewind.undo()}")


# a fixed banner + a rule between each section (R124a) — plain
# "[prompt]\n...\n\n[response]\n..." concatenation read as one run-on block
# with no visual seam between "the question" and "the answer"
_SEP = "-" * 10


def _last_turn_answer_text(engine: Engine) -> str:
    """R256: everything the model SAID during the last turn, in order.

    Was `engine.last_response()` — the final assistant message alone. On a
    turn that used tools that is one link of a chain (narrate, call, narrate,
    call, answer), and the substantive reply is usually an intermediate one
    while the last is a short wrap-up: a real "back and forth" turn copied as
    the prompt plus `"Done."`, with the analysis the user wanted dropped.

    Tool CALLS are kept, as a one-line marker each, because the narration
    around them stops making sense without them ("checking the server next"
    followed immediately by a conclusion). Tool RESULTS are left out: a
    single one can be `tools.TOOL_OUTPUT_LIMIT` (60KB) of machine output, and
    `/copy-last` is for what the model said. `/copy-all` remains the whole
    chat; `/copy` remains one reply."""
    parts: list[str] = []
    for msg in engine.last_turn_messages():
        if msg.get("role") != "assistant":
            continue                      # tool results — see the docstring
        text = _assistant_text(msg).strip()
        if text:
            parts.append(text)
        for call in msg.get("tool_calls") or []:
            name = (call.get("function") or {}).get("name") or call.get("name")
            if name:
                parts.append(f"  → {name}")
    return "\n\n".join(parts)


def _last_turn_everything_text(engine: Engine) -> str:
    """`/copy-turn`: `_last_turn_answer_text` plus what the tools did — each
    call as the command/arguments that ran, then its output in full. No cap:
    this is the copy to reach for when the output is the point."""
    parts: list[str] = []
    for msg in engine.last_turn_messages():
        if msg.get("role") == "tool":
            out = msg.get("content")
            parts.append(f"```\n{out if isinstance(out, str) else ''}\n```")
            continue
        if msg.get("role") != "assistant":
            continue
        text = _assistant_text(msg).strip()
        if text:
            parts.append(text)
        for call in msg.get("tool_calls") or []:
            fn = call.get("function") or {}
            name = fn.get("name") or call.get("name")
            if name:
                parts.append(sessions.format_tool_call(
                    name, fn.get("arguments", call.get("arguments"))))
    return "\n\n".join(parts)


def _raw_last_response_text(engine: Engine, fe: TerminalFrontend,
                            everything: bool = False) -> str:
    """Last turn's RAW record (R124): the prompt that started it, the
    reasoning (if any), then everything the model said (R256 — the whole
    turn, not just its final message). Unlike `/copy`/`engine.
    last_response()`, this deliberately includes the prompt and thinking —
    the one place either is allowed to leave the buffer/history."""
    prompt = engine.last_prompt()
    think = fe.think_buffer
    answer = (_last_turn_everything_text(engine) if everything
              else _last_turn_answer_text(engine))
    parts = []
    if prompt:
        parts.append(f"[prompt]\n{prompt}")
    if think:
        parts.append(f"[thinking]\n{think}")
    parts.append(f"[response]\n{answer}" if (prompt or think) else answer)
    if len(parts) == 1:
        return parts[0]
    return f"{_SEP}\n{_SEP}\n\n" + f"\n\n{_SEP}\n\n".join(parts)


def _last_copyable_text(engine: Engine, fe: TerminalFrontend) -> tuple[str, str]:
    """Whichever happened more recently: the last LLM turn's raw response
    (thinking included, via `_raw_last_response_text`) or — in the TUI's
    bash mode, which has no `engine`/session concept of its own — the last
    shell command's captured output, same text `!<cmd>` printed. Returns
    (text, label); label feeds the caller's copy-confirmation message.
    Falls back to LLM-only behavior for frontends without TUI bash state
    (e.g. the classic REPL, where `!<cmd>` isn't captured at all)."""
    tui = getattr(fe, "_tui", None)
    bash_text = getattr(tui, "_last_bash_output", "") if tui else ""
    bash_at = getattr(tui, "_last_bash_at", 0.0) if tui else 0.0
    llm_at = getattr(tui, "_last_llm_at", 0.0) if tui else 0.0
    llm_text = _raw_last_response_text(engine, fe)
    # R208: both branches go to the clipboard. `bash_text` is subprocess
    # output and `llm_text` is the raw model reply — the two sources the
    # sanitizer exists for, neither of which has passed through it here.
    if bash_text and (not llm_text or bash_at >= llm_at):
        return _outbound(bash_text), "command output"
    return _outbound(llm_text), "raw response"


def _outbound(text: str) -> str:
    """R208: strip terminal escapes from text on its way OUT of Aurora — to
    the clipboard, or to a file the user will later `cat`.

    The sanitizer's own comment has claimed since R170l that "neither the
    display NOR anything copied out of it (/copy-all, session export) carries
    the raw sequence". Only the first half was true. The TUI sanitizes its own
    `_chat` DISPLAY buffer, but `/copy-all` and `/export` both read
    `session.export_markdown()`, which walks the session JSONL — written by
    the engine from the RAW model text, which never passes through any of
    that. So a payload in a reply reached the clipboard (where pasting it
    into a terminal fires it) and the exported .md.

    It lives here, at the UI layer, because that is the boundary that matters:
    an escape is inert inside the log and dangerous the moment it reaches a
    terminal. It also has to live here — `session.py` is engine-side, and
    `test_engine_never_imports_concrete_ui_module` forbids it reaching for
    this."""
    return strip_dangerous_escapes(text)


def _all_chat_text(engine: Engine) -> str:
    """The whole session transcript (questions + answers, tool calls) as
    markdown — same text `/export` writes to a file, via
    `session.export_markdown()`. No reasoning: matches the standing rule
    that thinking never enters history/`/copy`/exports."""
    return _outbound(sessions.export_markdown(engine.session.id))


def _cost_report(engine: Engine) -> str:
    """`/cost` (R92, narrowed by R166): per-model token + $ breakdown
    ACROSS EVERY SESSION on this machine — a single session's breakdown
    lives in `/context <id>` now (its own tree, not a duplicate command),
    which frees `/cost` from the `[all]` argument that meant two different
    things depending on which command you were reading it in. Pure read
    over data Aurora already writes on every turn — no new accounting.

    Bug fix (2026-07-27): R168 made the status bar's `$` price CLICKABLE →
    runs this exact command — but the bar shows `engine.context_stats().
    cost_usd`, THIS SESSION's own accrued cost, while this report has always
    been the cross-session total (R166). Clicking "$3.31" and landing on a
    report whose bottom line says "$8.6359" reads as a miscalculation; both
    numbers were always correct for what they measure, there was just no
    line connecting them. The trailing note below states the current
    session's figure explicitly so the two numbers reconcile instead of
    just disagreeing."""
    from . import ctxtree
    rows = sessions.usage_all_sessions()
    if not rows:
        return "· no sessions yet"
    lines, total = ctxtree.model_breakdown_lines(rows)
    out = [f"{BOLD}token usage — all sessions{RESET}", *lines]
    # trim the trailing zeros BEFORE wrapping in colour codes — rstrip on the
    # wrapped string is a no-op with colours on and eats digits with them off
    total_str = f"${total:,.4f}".rstrip("0").rstrip(".")
    out.append(f"  {BOLD}total  {total_str}{RESET}")
    stats = engine.context_stats()
    if stats.cost_known:
        this_str = f"${stats.cost_usd:,.4f}".rstrip("0").rstrip(".")
        out.append(dim(f"  (this session so far: {this_str} — the number on "
                       f"the status bar; already included in the total above)"))
    return "\n".join(out)


def _on_off(arg: str, current: bool, bare_flips: bool) -> bool | None:
    """R453: the one argument rule for every on/off command. `on`/`off` set
    it; a bare command flips a display toggle (`bare_flips`) and leaves a
    setting as it is (it just shows it, so checking `/redact` never turns
    redaction off); anything else is None, for the caller's usage line."""
    a = arg.strip().lower()
    if a in ("on", "off"):
        return a == "on"
    if not a:
        return (not current) if bare_flips else current
    return None


def _copy_cmd(engine: Engine, fe: TerminalFrontend, arg: str) -> None:
    """R453 (#12): `/copy [what]`, the one copy command. Each message says
    what was actually copied."""
    what = arg.strip().lower()
    label = ""
    if not what:
        # R256: the final reply of the last turn (skips a trailing tool-call-
        # only message, never reaches back into an earlier turn)
        text, label = _outbound(engine.last_turn_final_reply()), "last reply"
        if not text:
            print("· no reply in the last turn to copy")
            return
    elif what.isdecimal():
        n = int(what)
        text, label = _outbound(engine.nth_response(n)), (
            "last response" if n == 1 else f"response {n} back")
    elif what == "turn":
        text = _outbound(_raw_last_response_text(engine, fe))
        label = "last turn (prompt, thinking, replies)"
    elif what == "full":
        text = _outbound(_raw_last_response_text(engine, fe, everything=True))
        label = "whole last turn (thinking, commands and output included)"
    elif what == "all":
        text, label = _all_chat_text(engine), "whole chat"
        if not text.strip():
            print("· nothing to copy yet")
            return
    elif what == "bash":
        tui = getattr(fe, "_tui", None)
        text = _outbound(getattr(tui, "_last_bash_output", "") if tui else "")
        label = "last bash-mode output"
        if not text:
            print("· no bash-mode output to copy")
            return
    elif what == "last":
        text, label = _last_copyable_text(engine, fe)
        label = ("last bash-mode output (it came after the last turn)"
                 if label == "command output"
                 else "last turn (prompt, thinking, replies)")
    else:
        print(COPY_USAGE)
        return
    if not text:
        print("· no such response")
        return
    print(f"· {label} copied via {clipboard.copy(text)}")


def _persist_display(engine: Engine, key: str, on: bool) -> None:
    """R453: `/thinking` and `/markdown` are saved like `/multiline` (they
    are read back from `runtime:` at start-up). A config that cannot be
    written keeps the change for this session."""
    from .config import persist_runtime_value
    try:
        persist_runtime_value(engine.cfg, key, on)
    except (OSError, KeyError, TypeError) as e:
        print(dim(f"  (not saved: {e})"))


def _handle_command(engine: Engine, fe: TerminalFrontend, line: str) -> bool:
    """Returns False to exit the REPL."""
    cmd, _, arg = line[1:].partition(" ")
    typed = cmd.strip()
    cmd, arg = typed.lower(), arg.strip()
    cmd, arg = _resolve_copy_alias(cmd, arg)                 # R453

    # `/<cmd> help` (alias `man`) — feature request, 2026-07-27: works for
    # EVERY command uniformly, checked once here rather than wired into
    # each branch below, so a new command gets it for free. Prints the
    # SAME text `--man`'s COMMANDS section shows for this command (one
    # source, `man.command_man` — see man.py's docstring), not the terse
    # one-line `COMMAND_INFO` blurb autocomplete already shows. Checked
    # before the exit/quit short-circuit so `/exit help` explains rather
    # than exiting. Trade-off, accepted: a command whose own argument
    # could legitimately BE the literal word "help"/"man" (e.g. searching
    # session logs for that word via `/search help`) can't reach that
    # argument this way — narrow enough not to block on.
    if arg.lower() in ("help", "man") and cmd in COMMAND_INFO:
        from . import man
        text = man.command_man(cmd)
        print(f"{CYAN}{BOLD}/{cmd}{RESET}\n{text}" if text
              else f"· {COMMAND_INFO[cmd]}")
        return True

    if cmd in ("exit", "quit"):
        return False
    if cmd == "help":
        print(help_text())
    elif cmd == "model":
        sub, _, rest = arg.partition(" ")
        if sub.lower() == "add":
            _add_model_cmd(engine, rest.strip())
        elif sub.lower() in ("remove", "rm"):
            _remove_model_cmd(engine, rest.strip())
        else:
            _pick_model(engine, fe)
    elif cmd == "clear":
        engine.clear()
        print("· history cleared")
    elif cmd == "reset":
        engine.reset()
        print("· full reset — history and system prompt cleared")
        if bootstrap.load(".")[0] and confirm("Re-run bootstrap?"):
            _run_bootstrap(engine, fe)
    elif cmd == "compact":
        fe.cancel_event.clear()
        from .engine import CompactFailed
        try:
            n = engine.compact_history(notify=fe.notify, cancel=fe.cancelled)     # R658: Esc stops it
        except CompactFailed as e:                                                # R706
            print(f"· not compacted: {e} — nothing was removed")
            return
        print(f"· compacted {n} messages into one" if n else "· nothing to compact")
    elif cmd == "copy":
        _copy_cmd(engine, fe, arg)
    elif cmd == "redact":
        if arg.lower() == "allowlist":
            n = len(engine.secret_allowlist)
            print(f"· {n} allowlisted value{'s' if n != 1 else ''} "
                 f"(usage: /redact allowlist clear)")
        elif arg.lower() == "allowlist clear":
            engine.clear_secret_allowlist()
            print("· allowlist cleared")
        else:
            on = _on_off(arg, engine.redact_secrets, bare_flips=False)   # R453
            if on is None:
                print("· usage: /redact on|off | /redact allowlist [clear]")
                return True
            if on != engine.redact_secrets:
                engine.set_redact_secrets(on)
            print(f"· secret redaction {'ON' if engine.redact_secrets else 'OFF'} "
                 f"(persisted; usage: /redact on|off | /redact allowlist [clear])")
    elif cmd == "cost":
        if arg.strip():
            # R171/I1: /cost (all sessions) and /context <id> (one session's
            # tree) are two commands both named around "cost" with different
            # scopes — `/cost <id>` doing what `/context <id>` does removes
            # the need to remember which command takes an id.
            from . import ctxtree
            print(ctxtree.report(engine, arg))
        else:
            print(_cost_report(engine))
    elif cmd == "context":
        from . import ctxtree
        print(ctxtree.report(engine, arg))
    elif cmd == "cache":
        on = _on_off(arg, engine.prompt_cache, bare_flips=False)    # R453
        if on is None:
            print("· usage: /cache [on|off]")
            return True
        if on != engine.prompt_cache:
            engine.set_prompt_cache(on)
        state = "ON" if engine.prompt_cache else "OFF"
        active = "yes" if engine.cache_enabled() else "no (this model)"
        print(f"· prompt caching {state} (persisted) · active on the current "
              f"model: {active}\n"
              + dim("  marks the system prompt as cacheable so the bootstrap "
                    "preamble isn't re-billed every tool iteration; /cost "
                    "shows the hits"))
    elif cmd == "autocompact":
        if arg.lower() in ("on", "off"):
            engine.set_auto_compact(arg.lower() == "on")
        elif arg.lower().startswith("keep="):
            try:
                engine.set_compact_keep_recent_tokens(int(arg.split("=", 1)[1]))
            except ValueError as e:
                # R200: show WHY. The setter now range-checks and raises with
                # a reason, and "usage:" alone would hide it behind a line
                # that looks like the input was unparseable when it parsed
                # fine and was simply out of range.
                print(f"· {e}" if str(e).startswith(("keep", "threshold"))
                      else "· usage: /autocompact keep=<tokens>")
        elif arg.strip():
            try:
                engine.set_auto_compact_threshold_pct(float(arg.strip()))
            except ValueError as e:
                print(f"· {e}" if str(e).startswith(("keep", "threshold"))
                      else "· usage: /autocompact on|off|<pct>|keep=<tokens>")
        state = "ON" if engine.auto_compact else "OFF"
        print(f"· auto-compact {state} (persisted) — folds older history "
              f"once context hits {engine.auto_compact_threshold_pct:.0f}%, "
              f"keeping the last ~{engine.compact_keep_recent_tokens} tokens "
              "raw\n"
              + dim("  /autocompact on|off · /autocompact <pct> · "
                    "/autocompact keep=<tokens>"))
    elif cmd == "fallback":
        on = _on_off(arg, engine.model_fallback, bare_flips=False)  # R453
        if on is None:
            print("· usage: /fallback [on|off]")
            return True
        if on != engine.model_fallback:
            engine.set_model_fallback(on)
        state = "ON" if engine.model_fallback else "OFF"
        chain = ", ".join(m.get("model", "?") for m in engine._fallback_models())
        print(f"· model fallback {state} (persisted) — on a hard provider "
              f"failure, retries the turn against the next model with a "
              f"usable key\n" + dim(f"  chain from {engine.current.get('model')}: "
                                   f"{chain or '(no other model with a usable key)'}"))
    elif cmd == "auto-approve":
        if arg.lower() in ("on", "off"):
            engine.auto_approve = arg.lower() == "on"
        elif arg:
            print("· usage: /auto-approve on|off")
            return True
        state = "ON — every gated tool call runs unprompted" \
            if engine.auto_approve else "OFF"
        print(f"· auto-approve {state} (this session only — "
              f"denylist rules and secret detection still apply)")
    elif cmd == "budget":
        _budget_cmd(engine, arg)
    elif cmd == "try":
        _try_cmd(engine, fe, arg)
    elif cmd == "plan":
        if arg.lower() in ("on", "off"):
            engine.plan_mode = arg.lower() == "on"
        elif arg:
            print("· usage: /plan on|off")
            return True
        print("· plan mode ON — the model can read and explore, but nothing "
              "that needs approval runs; /plan off to let it act"
              if engine.plan_mode else "· plan mode OFF")
    elif cmd == "multiline":
        on = _on_off(arg, engine.multiline, bare_flips=True)        # R453
        if on is None:
            print("· usage: /multiline [on|off]")
            return True
        engine.set_multiline(on)
        print(f"· multiline {'ON' if engine.multiline else 'OFF'} "
              f"(Enter inserts newline, Alt+Enter submits; persisted)")
    elif cmd == "thinking":
        on = _on_off(arg, fe.show_thinking, bare_flips=True)        # R453
        if on is None:
            print("· usage: /thinking [on|off]")
            return True
        fe.show_thinking = on
        _persist_display(engine, "show_thinking", on)
        print(f"· live thinking view {'ON (dim stream)' if fe.show_thinking else 'OFF (marker only)'} (persisted)")
    elif cmd == "markdown":
        on = _on_off(arg, fe.render_md, bare_flips=True)            # R453
        if on is None:
            print("· usage: /markdown [on|off]")
            return True
        fe.render_md = on
        _persist_display(engine, "render_markdown", on)
        print(f"· markdown rendering {'ON' if fe.render_md else 'OFF (raw text)'} (persisted)")
    elif cmd == "status":
        h = engine.provider_health()
        mark = f"{GREEN}✔{RESET}" if h["ok"] else f"{RED}✘{RESET}"
        print(f"  {mark} {engine.current.get('model')} — {h['detail']}")
        for line in diagnosis_lines(engine, h):
            print(line)
        print(core_line(engine))                                      # R584
    elif cmd == "allowlist" and arg.strip().lower() in ("audit", "prune"):
        found = approve.audit()
        if not found:
            print("· allowlist is clean — nothing to prune")
        for tool, rows in found.items():
            print(f"  {tool}:")
            for rule, why in rows:
                print(f"    - {rule}   {dim(why)}")
        if found and arg.strip().lower() == "prune":
            if input("remove these rules? [y/N] ").strip().lower() == "y":
                print(f"· removed {approve.prune()} rule(s)")
        elif found:
            print(dim("· /allowlist prune removes them (you will be asked to approve "
                      "those commands again)"))
    elif cmd == "allowlist":
        data = approve.load()
        for k, v in approve.session_rules().items():       # R334
            print(f"  {k} (this session only):")
            for rule in v:
                print(f"    - {rule}")
        legacy = set(approve.legacy_rules(data))
        for k, v in data.items():
            print(f"  {k}:")
            for rule in v:
                mark = dim("  (legacy single-token — exact match only; "
                           "consider removing)") if rule in legacy else ""
                print(f"    - {rule}{mark}")
            if not v:
                print("    (empty)")
        print(f"· edit: {approve._path()}")
    elif cmd == "denylist":
        data = approve.load_deny()
        if not data:
            print("  (empty — nothing is denied by policy)")
        for k, v in data.items():
            print(f"  {k}:")
            for rule in v:
                print(f"    - {rule}")
        print(f"· edit: {approve._deny_path()}")
    elif cmd == "rewind":
        _rewind_cmd(arg)
    elif cmd == "undo":
        _undo_cmd()
    elif cmd == "diff":
        _diff_cmd(engine)
    elif cmd == "commit":
        _commit_cmd(engine, fe, arg)
    elif cmd == "resume":
        rows = sessions.list_sessions()
        if not rows:
            print("· no past sessions")
            return True
        for i, (sid, mtime, first) in enumerate(rows, 1):
            print(f"  {i}. {sid}  {mtime}  {first}")
        raw = input("session #: ").strip()
        if raw.isdecimal() and 1 <= int(raw) <= len(rows):
            sid = rows[int(raw) - 1][0]
            n = engine.resume_from(sid)
            print(f"· resumed {sid} ({n} turns)")
        elif raw:
            print("· no such session — enter a number from the list, or empty to cancel")
    elif cmd == "sessions":
        limit = int(arg) if arg.isdecimal() else 20
        rows = sessions.list_sessions(limit=limit)
        if not rows:
            print("· no past sessions")
            return True
        for i, (sid, mtime, first) in enumerate(rows, 1):
            mark = "  (current)" if sid == engine.session.id else ""
            print(f"  {i}. {sid}  {mtime}  {first}{mark}")
    elif cmd == "search":
        if not arg:
            print("· usage: /search <text>")
            return True
        rows = sessions.search_sessions(arg)
        if not rows:
            print("· no matches")
            return True
        for i, (sid, mtime, event, snippet) in enumerate(rows, 1):
            print(f"  {i}. {sid}  {mtime}  ({event}) …{snippet}…")
        raw = input("resume session #, or empty to cancel: ").strip()
        if raw.isdecimal() and 1 <= int(raw) <= len(rows):
            sid = rows[int(raw) - 1][0]
            n = engine.resume_from(sid)
            print(f"· resumed {sid} ({n} turns)")
        elif raw:
            print("· no such session — enter a number from the list, or empty to cancel")
    elif cmd == "export":
        # R263: an optional id/prefix exports a PAST session straight from
        # its on-disk log, no `/resume` (and no mutation of the live
        # engine/current session) required — `export_markdown` already read
        # from disk by id; only the arg-parsing here was missing.
        sid = engine.session.id
        if arg.strip():
            try:
                sid = sessions.resolve_session_id(arg.strip())
            except ValueError as e:
                print(f"· {e}")
                return True
        out = f"aurora-session-{sid}.md"
        # R207: `open(out, "w")` used the LOCALE's encoding, so exporting a
        # transcript containing any non-ASCII — an em dash, a non-English
        # reply, unicode in a code block — raised UnicodeEncodeError under
        # LANG=C. And mode "w" truncates before it encodes, so the failure
        # left a 0-byte .md behind. `write_text_atomic` pins UTF-8 and lands
        # the file whole or not at all.
        write_text_atomic(out, _outbound(sessions.export_markdown(sid)))   # R208, R263
        print(f"· wrote {out}")
    elif cmd == "skills":
        print(skills.listing(engine.cfg.get("_base_dir"),
                             engine.cfg.get("doc_skill_roots")))
    elif cmd == "extensions" and arg.split(" ", 1)[0] == "new":
        ext_name = arg.split(" ", 1)[1].strip() if " " in arg else ""
        if not ext_name:
            print("· usage: /extensions new <name>")
        else:
            try:
                path = extensions.scaffold(ext_name)
                print(f"· wrote {path}\n"
                     f"  edit SPEC + the tool function, then restart Aurora to load it")
            except FileExistsError as e:
                print(f"· already exists: {e}")
            except ValueError as e:
                print(f"· {e}")
    elif cmd == "extensions":
        ext_specs = _extension_tool_specs()
        if not ext_specs:
            print("· no extensions loaded")
        else:
            print(f"· {len(ext_specs)} extension tool"
                 f"{'s' if len(ext_specs) != 1 else ''} loaded:")
        for s in ext_specs:
            print(f"  {s['name']}  {dim(s['description'])}")
        if engine.extension_warnings:
            print("· warnings:")
            for w in engine.extension_warnings:
                print(f"    - {w}")
        print(dim(
            "  bundled with Aurora: mcp_* (config.yaml's mcp_servers:), "
            "lint_check\n"
            "  add your own: drop a .py file (SPEC + RUNNERS) into "
            f"{aurora_home() / 'extensions'}\n"
            "  full docs: documents/EXTENSIONS.md in the Aurora repo"))
    elif cmd == "bootstrap":
        _bootstrap_cmd(engine, fe, arg)
    elif cmd == "nano":
        tui = getattr(fe, "_tui", None)
        if tui is None:
            print("· /nano only works in the full-screen TUI")
        elif not arg:
            print("· usage: /nano <file>")
        else:
            from pathlib import Path
            # check_busy=False: this call IS the worker's own dispatch of
            # `/nano` (the worker set self._busy True for this very line
            # right before reaching here), so the busy guard — meant for
            # the OTHER entry point, a mouse click racing an unrelated
            # command — would always find "itself" busy and self-block.
            tui.open_nano(Path(arg).expanduser(), check_busy=False)
    elif "/" in cmd:
        # A skill name never contains "/", so `/Users/x/photo.jpg copy it`
        # is a pasted absolute path opening a normal prompt, not a command.
        _run_turn(engine, fe, line)
    else:  # /name args → a skill (R11), or a doc skill (R247)
        base_dir = engine.cfg.get("_base_dir")
        found = skills.discover(base_dir)
        name = typed if typed in found else cmd        # R658: a skill file may have capitals in its name
        if name in found:
            print(skills.run(name, arg, base_dir))
        elif (skills.load_doc(cmd, engine.cfg.get("doc_skill_roots")) is None
              and starts_with_path(line)):
            # R453: `/tmp is full` — no skill by that name, and the word is an
            # existing path: a message, not "[unknown skill: /tmp]"
            _run_turn(engine, fe, line)
        else:
            _run_doc_skill(engine, fe, cmd, arg)
    return True


def _run_doc_skill(engine: Engine, fe: TerminalFrontend, name: str,
                   arg: str) -> None:
    """R247: `/name` for a Markdown SKILL.md (Claude Code-shaped,
    discovered via `doc_skill_roots`) — unlike an executable skill there is
    nothing to subprocess, so the body is fed to the model as a real,
    tool-enabled turn instead of being printed. Same mechanism `/bootstrap`
    already uses to turn a saved file into a prompt (`_run_turn`), not a
    new one — a doc skill is not different in kind from a bootstrap prompt,
    only in where it's discovered from."""
    text = skills.load_doc(name, engine.cfg.get("doc_skill_roots"))
    if text is None:
        print(f"[unknown skill: /{name} — try /skills]")
        return
    if arg:
        text += f"\n\n---\nAdditional instructions for this invocation: {arg}"
    print(dim(f"· loading skill '{name}'..."))
    engine.session.log("skill_doc", name=name, chars=len(text))
    _run_turn(engine, fe, text, is_bootstrap=False)


# R347: commands that Enter on a lone suggestion must only TYPE (then wait):
# the ones that take parameters, and the ones that destroy or commit something.
TYPED_ONLY_COMMANDS = frozenset({
    "redact", "cache", "autocompact", "fallback", "try", "budget", "plan",
    "auto-approve", "search", "nano", "commit",           # take parameters
    "clear", "reset", "undo", "rewind", "quit", "exit",   # destroy / leave
})


def model_sanity(engine: Engine, timeout: float = 2.0) -> list[tuple[dict, str]]:
    """R580: the configured models that cannot work on this machine, with why: each local/LAN entry's own health
    probe (all at once, `timeout` in total). An Ollama entry on a machine without Ollama says so. Hosted entries
    (no probe) are never listed. Never raises."""
    import threading
    from . import diagnose
    bad: list[tuple[dict, str]] = []
    lock = threading.Lock()

    def check(m):
        pcfg = (engine.cfg.get("providers") or {}).get(m.get("provider"), {}) or {}
        base = pcfg.get("base_url")
        base = base[0] if isinstance(base, list) and base else base or ""
        if diagnose.server_installed(pcfg.get("type") == "ollama", str(base)) is False:
            with lock:                                   # known without a probe
                bad.append((m, "Ollama is not installed on this machine"))
            return
        try:
            provider = engine.probe_provider_for(m)
            fn = getattr(provider, "model_health", None) if provider else None
            h = fn(m.get("model")) if callable(fn) else None
        except Exception:
            return
        if h is None or h.get("ok"):
            return
        why = h.get("detail") or "unavailable"
        with lock:
            bad.append((m, why))
    threads = [threading.Thread(target=check, args=(m,), daemon=True) for m in engine.list_models()]
    for t in threads:
        t.start()
    import time
    end = time.monotonic() + timeout
    for t in threads:
        t.join(max(0.0, end - time.monotonic()))
    with lock:
        return sorted(bad, key=lambda r: (str(r[0].get("provider")), str(r[0].get("model"))))


def _report_model_sanity(engine: Engine) -> None:
    """R580: one startup line naming the configured models that will not work here."""
    try:
        bad = model_sanity(engine)
    except Exception:
        return
    engine.unusable_models = {(m.get("provider"), m.get("model")): why for m, why in bad}
    if bad:
        rows = "; ".join(f"{m.get('provider')} · {m.get('model')} ({why})" for m, why in bad)
        print(f"{YELLOW}· {len(bad)} configured model{'s' if len(bad) > 1 else ''} won't work here: {rows}"
              f" — they can't be picked; remove them from config.yaml{RESET}")


def _offer_model_picker(engine: Engine, fe, health: dict) -> None:
    """R345: the default model failed its startup check — open the model picker
    right away (rows already carry per-model health warnings) so the user can
    switch; Esc / blank keeps going. Never raises: a broken picker must not
    stop the session from starting."""
    _report_model_sanity(engine)          # R580
    if not health or health.get("ok") or not engine.list_models():
        return
    try:
        print(dim("· pick a model to start with, or Esc to start without one" if not engine.current.get("model")
                  else "· pick another model to start with, or Esc to keep this one"))
        _pick_model(engine, fe)
    except Exception:
        pass


def core_line(engine: Engine) -> str:
    """R584: `  core     …` — which agent loop the turns run on, and the binary; yellow when it is not the
    release core that is the default. Shared by both front ends' startup header and `/status`."""
    from . import turncore
    try:
        text, warn = turncore.active().describe(engine)
    except Exception as e:                       # a header line must never stop the session from starting
        text, warn = f"unknown ({e.__class__.__name__})", True
    return f"  core     {YELLOW}{text}{RESET}" if warn else f"  core     {dim(text)}"


def diagnosis_lines(engine: Engine, health: dict) -> list[str]:
    """R345: the `cause:` / `fix:` lines under a failed model line (empty when
    the backend is fine). Shared by the startup header (both front ends) and
    `/status`, so they always say the same thing."""
    try:
        d = engine.diagnosis_for(health)
    except Exception:
        return []
    if d is None:
        return []
    from . import diagnose
    return [line.replace("cause:", f"{YELLOW}cause:{RESET}", 1)
                .replace("fix:  ", f"{YELLOW}fix:{RESET}  ", 1)
            for line in diagnose.render(d)]


def _banner(engine: Engine) -> dict:
    """Clear the screen and show a compact session card at startup."""
    import os

    from . import __version__ as version

    if sys.stdout.isatty():
        sys.stdout.write("\033[2J\033[H")  # clear + cursor home

    h = engine.provider_health()
    mark = f"{GREEN}✔{RESET}" if h["ok"] else f"{RED}✘{RESET}"

    info_lines = [f"{CYAN}{BOLD}Aurora{RESET} {dim(version)}",
                  # R215: `.get('model')` is None with no model configured
                  # (`/model remove` of the last entry, R81) and rendered as
                  # the literal word "None" beside "✘ no model configured".
                  f"  model    {BOLD}{engine.current.get('model') or '(none)'}"
                  f"{RESET}  "
                  f"{mark} {dim(h['detail'])}",
                  *diagnosis_lines(engine, h),
                  core_line(engine),                                  # R584
                  f"  cwd      {os.getcwd()}",
                  f"  session  {engine.session.id}"
                  + (dim(f"  ({len(engine.messages)} messages resumed)")
                     if engine.messages else "")]
    n_ext = len(_extension_tool_specs())
    if n_ext:
        info_lines.append(f"  extensions  {n_ext} tool"
                          f"{'s' if n_ext != 1 else ''} loaded"
                          + dim("  (/extensions for details)"))
    print("\n".join(info_lines))
    print()
    return h


# ── main loop ─────────────────────────────────────────────────────────────
def run(engine: Engine) -> None:
    fe = TerminalFrontend(
        show_thinking=bool(engine.runtime.get("show_thinking", False)),
        render_md=bool(engine.runtime.get("render_markdown", True)))
    keystore.set_prompter(fe.ask_secret)  # engine key prompts go through us

    # the agent starts with NO project knowledge — only the user's saved
    # bootstrap prompt (below) introduces any init ritual
    health = _banner(engine)
    _offer_model_picker(engine, fe, health)

    # startup ask: fires whenever a non-empty bootstrap prompt exists;
    # skipped when resuming (--continue) — the session already has context
    bp_text, bp_source = bootstrap.load(".")
    if bp_text and not engine.messages:
        first = next((l for l in bp_text.splitlines() if l.strip()), "")
        bp_url = bootstrap.source_url(".")
        print(f"{YELLOW}bootstrap prompt{RESET} [{bp_source}] "
              + dim(f"{len(bp_text)} chars"))
        print(dim(f"  “{_short(visible(first), 70)}”"))
        try:
            choice = _bootstrap_run_choice(bp_url)
        except (EOFError, KeyboardInterrupt):
            choice = "skip"
        if choice == "run":
            _run_bootstrap(engine, fe)
        elif choice == "download":
            _run_bootstrap(engine, fe, redownload=True)

    kb = KeyBindings()
    _ml_on = Condition(lambda: engine.multiline)
    _ml_off = Condition(lambda: not engine.multiline)

    # R213: Ctrl+J only when a human is typing. From a TERMINAL, Enter
    # arrives as `\r` (c-m); from a PIPE, every line ends with `\n` — which
    # IS c-j. Binding it to "insert a newline" therefore made piped input
    # unsubmittable: the buffer accumulated the line, EOF discarded it, and
    # `aurora --classic` exited 0 having silently done nothing. That is the
    # exact mode `__main__.py` documents as the fallback for "pipes, CI".
    # Not registering the binding at all (rather than filtering it) hands
    # `c-j` back to prompt_toolkit's own default, which accepts the line.
    if sys.stdin.isatty():
        @kb.add("c-j")   # Ctrl+J newline
        def _(event):
            event.current_buffer.insert_text("\n")

    @kb.add("space")
    def _(event):
        buf = event.current_buffer
        if not buf.text.lstrip().startswith("!") and _expand_typed_newline(buf):     # R699
            return
        buf.insert_text(" ")

    @kb.add("enter", filter=_ml_off)
    def _(event):
        event.current_buffer.validate_and_handle()

    @kb.add("enter", filter=_ml_on)
    def _(event):
        event.current_buffer.insert_text("\n")

    @kb.add("escape", "enter", filter=_ml_on)
    def _(event):
        event.current_buffer.validate_and_handle()

    @kb.add("escape", "m")
    def _(event):
        engine.set_multiline(not engine.multiline)
        fe.notify(f"multiline {'ON (Enter newline, Alt+Enter submit)' if engine.multiline else 'OFF'}")

    ps = PromptSession(key_bindings=kb, bottom_toolbar=_footer(engine),
                       completer=SlashCompleter(engine.cfg.get("_base_dir")),
                       complete_while_typing=True, enable_suspend=True)

    while True:
        try:
            with patch_stdout():
                line = ps.prompt(_prompt_message())
        except KeyboardInterrupt:
            continue  # Ctrl+C at the prompt: just redraw (R17)
        except EOFError:
            break
        line = _typed_line(line)
        if not line:
            continue
        if line == "?":  # same gesture as ! for bash mode
            print(help_text())
            continue
        if line.startswith("!"):  # local bash, no LLM (R10)
            from . import tools as _tools
            try:
                subprocess.run(line[1:], shell=True,                # R452: bash
                               executable=_tools._shell_executable())
            except KeyboardInterrupt:      # R658: Ctrl+C stops the command, not Aurora
                print()
            except OSError as e:
                print(f"{RED}✗ {e}{RESET}")
            continue
        # R214: a prompt anywhere UNDER here (a menu, a guidance comment, a
        # paste) reads stdin too, and its EOF used to escape `run()` entirely
        # and print a traceback. `select()` now answers EOF safely for the
        # menus that matter; this is the backstop for the rest, and it ends
        # the session exactly the way EOF at the main prompt already does.
        try:
            if line.startswith("/"):
                if not _handle_command(engine, fe, line):
                    break
                continue
            _run_turn(engine, fe, line)
        except EOFError:
            break
        except KeyboardInterrupt:          # R658: Ctrl+C at a question drops the command, not the session
            print(dim("· cancelled"))
        except Exception as e:             # R658: as the TUI's worker does
            print(f"\n{RED}✗ {e.__class__.__name__}: {e}{RESET}")

    print(f"\nResume this session with:\n  aurora --resume {engine.session.id}")
    print("bye")


def _show_exec_context(args: dict, V) -> None:
    """R303: `cwd` and `background` change what a command DOES (`rm -rf
    build` in the project vs in ~; a one-shot vs a detached job), yet the
    prompt showed only the command text, so the user approved a different
    action than the one that ran. Both are shown whenever set."""
    cwd = args.get("cwd")
    if cwd:
        print(f"  {dim('in:')} {BOLD}{V(str(cwd))}{RESET}")
    if args.get("background"):
        print(f"  {YELLOW}{BOLD}runs in the BACKGROUND (detached, keeps running){RESET}")
