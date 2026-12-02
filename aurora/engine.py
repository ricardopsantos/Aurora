"""Engine facade — the stable API a front end drives (R: clean UI/engine split).

The UI holds an Engine and a Frontend. It calls Engine methods (send, switch
model, compact, context stats) and passes its Frontend so the engine can stream
and prompt. The engine owns ALL conversation state (provider, model, messages,
session, config); the UI owns none of it. Neither imports the other's internals
— the only shared vocabulary is `frontend.Frontend` and the small dataclasses.

Swap the UI → write a new Frontend, reuse this Engine unchanged.
Improve the engine → keep these method signatures, the UI is untouched.
"""

import threading
import os
from threading import Lock as _Lock
import platform
from dataclasses import dataclass
from pathlib import Path

from . import (
    agent,
    config,
    extensions,
    keystore,
    rewind,
    tokens,
    tools,
)
from . import secrets as secretscan
from .config import load_config, persist_runtime_value
from . import diagnose
from .frontend import Frontend
from .paths import aurora_home, write_text_atomic
from .providers import make_provider
from .providers.base import ProviderError, usage_of
from .session import Session
from .turncore import CoreUnavailable

# R156: how much of the window a compaction's INPUT may occupy. The fold has
# to leave room for the ask's own wrapper, the summary coming back, and the
# recent tail being kept — half the window is the conservative split that
# holds on a 65k local context as well as a 200k remote one.
_COMPACT_INPUT_FRACTION = 0.5
# Used only while the real limit is still unknown (`_context_limit_nonblocking`
# returns 0 until /props answers). Sized for the smallest context Aurora
# realistically runs against, since guessing high here is what breaks.
_COMPACT_INPUT_TOKENS_FALLBACK = 16_000
# R158: room reserved for the reply the summarization request generates and
# for the ask's own wrapper text — the budget below sizes the summary INPUT,
# and the output has to land somewhere too.
_COMPACT_HEADROOM_TOKENS = 4_000
# A floor, so a session whose kept tail nearly fills the window still gets a
# usable summary rather than a one-line stub. Deliberately small: at this
# point the tail is the context that matters, and the alternative to a short
# summary is no fold at all.
_COMPACT_MIN_SUMMARY_TOKENS = 2_000
# R654: auto-compact with no summary cuts older messages short only from this
# full; below it the request still fits, so nothing is removed.
_COMPACT_CLIP_ABOVE_PCT = 95


def _base_system() -> str:
    """Always-on preamble: who Aurora is + real environment facts, so models
    don't guess relative paths or hallucinate a sandbox."""
    return (
        "You are Aurora, a terminal coding agent running directly on the "
        "user's machine.\n"
        f"Environment: {platform.system()} ({platform.machine()}), "
        f"cwd: {os.getcwd()}, home: {Path.home()}.\n"
        "Your tools operate on the REAL filesystem — you are NOT sandboxed. "
        "You may read any file or directory the user can (reads need no "
        "approval); writes, edits and shell commands ask the user first. "
        "Use absolute paths or ~ (e.g. ~/Desktop), not guesses relative to "
        "the cwd. If a path doesn't exist, list its parent instead of "
        "concluding you lack access. In shell commands, ALWAYS double-quote "
        "file paths — they often contain spaces or parentheses."
        + _converters_hint())


_MAC_APPS = {"soffice": "/Applications/LibreOffice.app/Contents/MacOS/soffice",
             "chrome": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"}


def _find(*names: str) -> str | None:
    import shutil
    for n in names:
        if shutil.which(n):
            return n
    return None


@__import__("functools").lru_cache(maxsize=None)
def _system_python_has(*mods: str) -> bool:
    """Whether the system python3 (the one run_command uses, not Aurora's venv) has every module. Looked up, not imported (R722):
    importing pandas took 0.4 s and 60 MB at every start."""
    import subprocess
    if not _find("python3"):
        return False
    try:
        return subprocess.run(["python3", "-c", "import sys, importlib.util as u; sys.exit(not all(map(u.find_spec, sys.argv[1:])))", *mods], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _converters_hint() -> str:
    """The document tools found on this machine (install.sh offers them) and how to convert with them, so a model asked
    for a PDF uses the right one: LibreOffice for office files, a headless browser for HTML (LibreOffice mangles HTML)."""
    office = _find("soffice", "libreoffice") or (f'"{_MAC_APPS["soffice"]}"' if os.path.exists(_MAC_APPS["soffice"]) else None)
    browser = (_find("chromium", "chromium-browser", "google-chrome", "google-chrome-stable")
               or (f'"{_MAC_APPS["chrome"]}"' if os.path.exists(_MAC_APPS["chrome"]) else None))
    exif = _find("exiftool")
    out = []
    if office:
        out.append(f'Office->PDF: {office} --headless --convert-to pdf --outdir DIR "FILE".')
    if browser:
        out.append(f'HTML->PDF (not LibreOffice): {browser} --headless --no-sandbox --user-data-dir=/tmp/aurora-chrome '
                   '--no-pdf-header-footer --print-to-pdf="OUT.pdf" "FILE.html".')
    if _find("pdftoppm"):
        out.append('PDF->PNG: pdftoppm -png -r 110 "IN.pdf" OUT; PDF->text: pdftotext; merge: pdfunite.')
    if _find("pandoc"):
        out.append('Markdown->Word/PDF: pandoc IN.md -o OUT.docx.')
    if _find("magick", "convert"):
        out.append(f'Resize/compress image: {_find("magick", "convert")} IN -resize 1600x -quality 80 OUT.jpg.')
    if _find("qpdf"):
        out.append('PDF pages: qpdf IN.pdf --pages . 2-3 -- OUT.pdf; rotate: qpdf IN.pdf --rotate=+90 OUT.pdf.')
    if _system_python_has("pandas", "openpyxl"):
        out.append('Excel/CSV: python3 with pandas + openpyxl (pd.read_excel, df.to_excel).')
    if _find("qrencode"):
        out.append('QR code: qrencode -o OUT.png "TEXT".')
    if _find("ocrmypdf"):
        out.append('Scanned PDF->searchable: ocrmypdf IN.pdf OUT.pdf.')
    if _find("ffmpeg"):
        out.append('Audio/video: ffmpeg -i IN OUT.mp3.')
    if exif:
        out.append('Metadata: exiftool "FILE".')
    return ("\nTools: " + " ".join(out)) if out else ""


def _unreachable(err: Exception, url: str = "") -> str:
    """R344: a connection failure as a sentence a person can act on, not
    `unreachable: [Errno 111] Connection refused`."""
    why = {
        "refused": "connection refused — is the server running?",
        "timeout": "no answer in time (server down?)",
        "dns": "host name does not resolve",
    }.get(diagnose.classify(err)) or str(err).strip() or err.__class__.__name__
    return f"unreachable: {why}"


def _health_fail(err: Exception, url: str = "") -> dict:
    """R345: a failed health result that also carries WHY, for the panel."""
    return {"ok": False, "detail": _unreachable(err, url),
            "kind": diagnose.classify(err), "url": url}


_SPEND_LOCK = threading.Lock()       # R712


class CompactFailed(RuntimeError):
    """R646: `compact_history(require_summary=True)` got no summary, so the history is untouched."""


@dataclass
class ContextStats:
    model: str
    used: int
    limit: int
    cost_usd: float
    session_id: str
    compactions: int = 0       # R159: folds so far THIS session, including
    # ones replayed from a resumed log — the status bar reads it live
    cost_known: bool = False   # only render the $ badge when this is True —
    # an unpriced model (local, or a remote model missing from
    # remote_context_limits.json) always has cost_usd == 0.0, which is
    # indistinguishable from "genuinely priced, $0 spent so far" without
    # this flag
    tok_per_s: float | None = None   # R352: session-average generation speed
    # (output tokens / seconds from first streamed token); None until measured
    local_model: str | None = None   # what the "local" sentinel is actually
    # serving right now (live `/props` name, cached) — the status bar renders
    # `local: <name>`, since "local" alone doesn't say which model is loaded.
    # None whenever the answer isn't known yet or the model isn't "local".

    @property
    def pct(self) -> float:
        return (self.used / self.limit * 100) if self.limit else 0.0


class Engine:
    def __init__(self, config_path: str, session_id: str | None = None):
        self.cfg = load_config(config_path)
        self.config_path = config_path            # R499: the core opens the same file
        self.session = Session(session_id)
        # R150e: coerce a YAML null. A bare `models:` line parses as None, and
        # `load_config`'s `cfg.setdefault("models", [])` does NOT replace it —
        # the key exists, so setdefault is a no-op. `_default_model`'s
        # `next(m for m in self.models …)` then raised TypeError during
        # construction: a crash at startup, on a hand-edited config.
        # `remove_model_entries` already guarded this exact None case, on one
        # side only.
        #
        # Also assigns THROUGH cfg rather than from a `.get()` default, so
        # `self.models` provably aliases `cfg["models"]` — the invariant
        # `add_model` depends on, since `config.persist_model_entry` appends
        # via `cfg.setdefault("models", []).append(...)`. That aliasing is not
        # currently breakable (load_config guarantees the key exists), so this
        # half is an invariant made explicit, not a bug being fixed.
        if not isinstance(self.cfg.get("models"), list):
            self.cfg["models"] = []
        self.models: list[dict] = self.cfg["models"]
        self.runtime = self.cfg.get("runtime", {})
        self.extension_warnings: list = []      # R658: a bad number is reported, never a crash at startup
        self.max_iterations = self._runtime_number("max_iterations", 5, int, lambda v: v > 0, "a positive number")
        self.web = bool(self.runtime.get("web_search", True))
        self.timeout = self._runtime_number("timeout", 300.0, float, lambda v: 0 < v <= 86_400, "between 0 and 86400")
        tools.set_command_timeout(self.timeout)  # run_command honours it too (R90g)
        tools.set_parallel_tools(self.runtime.get("parallel_tools", True))  # R94
        # R475/R606: `sandbox: all` (default) boxes the terminal's commands too (the web turns its own on in web/server.py)
        from . import sandbox as _sandbox
        from .paths import aurora_home as _ah
        self.sandbox_problem = ""
        if _sandbox.mode_from(self.runtime) == "all":
            self.sandbox_problem = tools.enable_sandbox(_sandbox.policy_from(self.runtime, str(_ah())))
        # R119: extensions (bundled — e.g. MCP — + user's ~/.aurora/extensions/).
        # Loaded once per Engine lifetime: an MCP extension's register() may
        # spawn child server processes, which must not happen on every turn.
        self._mcp_manager = None
        ext_specs, ext_runners, ext_warnings = extensions.discover(self, user=False)
        boxed = (_sandbox.mode_from(self.runtime) == "all" and not self.sandbox_problem and _sandbox.platform_tool() == "bwrap"
                 and self.runtime.get("extension_sandbox") is not False)
        more = extensions.discover_user(self.cfg, _sandbox.policy_from(self.runtime, str(_ah())) if boxed else None)   # R721
        ext_specs, ext_runners, ext_warnings = ext_specs + more[0], {**more[1], **ext_runners}, ext_warnings + more[2]
        # R187d: discover() guards import and register(), but this merge used
        # to run bare — so anything it raised escaped Engine construction and
        # Aurora refused to start over one bad extension file. set_extensions
        # now shape-checks its input; this is the outer net for the same
        # invariant (a broken extension costs its own tools, never the
        # session), since a future edit there shouldn't be able to break
        # startup either.
        try:
            ext_warnings += tools.set_extensions(ext_specs, ext_runners)
        except Exception as e:
            ext_warnings.append(
                f"extension tools could not be installed "
                f"({e.__class__.__name__}: {e}) — continuing without them")
            tools.set_extensions([], {})
        if self._mcp_manager is not None:
            ext_warnings += [f"mcp: {e}" for e in self._mcp_manager.errors]
        if self.sandbox_problem:  # R606: never silently unboxed
            ext_warnings.append(f"sandbox unavailable ({self.sandbox_problem}) — commands run unboxed")
        self.extension_warnings += ext_warnings
        self.redact_secrets = bool(self.runtime.get("redact_secrets", True))
        self.prompt_cache = bool(self.runtime.get("prompt_cache", True))  # R91
        # R118: silently fold OLDER history once context usage gets close to
        # the limit, instead of only ever showing the manual ">80%" hint and
        # letting a long session run into a hard context error.
        #
        # R154 turned this ON by default and moved the threshold to 80%. It
        # was opt-in ("it changes what the model can see without being
        # asked") and end-of-turn only, which is precisely the shape that
        # cannot save a long tool-heavy turn: the turn that overflows dies
        # BEFORE reaching the end-of-turn check, so the safety net only ever
        # ran on turns that didn't need it. A tool result the user never sees
        # accounted for is a worse surprise than a fold.
        self.auto_compact = bool(self.runtime.get("auto_compact", True))
        # R202: same invariant R200 put on the SETTERS, applied to the LOAD
        # path — which a hand edit reaches directly, and config.yaml is a file
        # Aurora explicitly invites the user to edit.
        self.auto_compact_threshold_pct = self._runtime_number(
            "auto_compact_threshold_pct", 80.0, float,
            lambda v: 0 < v <= 100, ">0 and <=100")
        self.compact_keep_recent_tokens = self._runtime_number(
            "compact_keep_recent_tokens", 20_000, int,
            lambda v: v > 0, "a positive number of tokens")
        # R58: hashes of confirmed false positives (secrets.hash_value) —
        # never the raw values, so config.yaml stays safe to commit/share
        self.secret_allowlist: set[str] = {
            h for h in (self.runtime.get("secret_allowlist") or []) if isinstance(h, str)} if isinstance(
            self.runtime.get("secret_allowlist"), list) else set()
        self.secret_session_keep: set[str] = set()      # R329
        self.last_health: dict | None = None            # R330
        self.multiline = bool(self.runtime.get("multiline", False))
        # R162: on a hard provider failure, retry the SAME turn against the
        # next configured model with a usable key before giving up — off by
        # default, since silently switching models mid-session is a real
        # behavior change some setups don't want (e.g. a fixed-model CI job).
        self.model_fallback = bool(self.runtime.get("model_fallback", False))
        # R262: `/auto-approve on|off` — deliberately session-only, NOT
        # read from runtime.yaml like model_fallback/multiline above. A
        # standing config-file bypass of the approval gate is a much bigger
        # foot-gun than a toggle that always starts back off on a fresh
        # run — the whole point is "stop nagging me right now", not "never
        # ask again on this machine".
        self.auto_approve = False
        self.plan_mode = False      # R339: session-only, like auto_approve
        # R348: lines typed while a turn runs, waiting to be read by the model
        # at the next tool-result boundary (the TUI's UI thread puts, the
        # worker thread drains).
        self._steer_notes: list[str] = []
        self._steer_lock = _Lock()
        # R340: spend caps in USD (0 = off). The per-session cap is session-only;
        # the daily cap is persisted in runtime.yaml. `_warned` keeps each 80%
        # warning to once.
        self.session_budget = 0.0
        self._reserved = 0.0         # R720: side requests under way
        self.daily_budget = self._runtime_number("daily_budget_usd", 0.0, float, lambda v: 0 <= v <= 10_000,
                                                 "0 to 10000")
        self._budget_warned: set[str] = set()
        self._unwritten: dict[str, float] = {}       # R712: {day: USD} the ledger could not take
        self.headless = False   # R314: set by headless.run — keeps --max-steps binding
        self.system = _base_system()
        self.messages: list[dict] = []
        self._used = 0
        self.compactions = 0   # R159
        # /diff: the shadow-repo checkpoint HEAD as of the START of the last
        # turn (None if no checkpoint existed yet) — set in `send()` before
        # the turn runs, so /diff can show exactly what THAT turn's approved
        # mutations changed, not the whole project's checkpoint history.
        self.last_turn_diff_base: str | None = None
        self._cost = 0.0
        self._gen_tokens = 0     # R352: session totals behind the t/s readout
        self._gen_secs = 0.0
        # R171/I8: whether ANY of the accrued `_cost` came from a round with
        # real pricing — `context_stats`'s `cost_known` used to ask only
        # whether the CURRENT model is priced, so a real accrued $ figure
        # from an earlier model went invisible (badge just disappears) the
        # moment `/model` switched to an unpriced one mid-session, reading
        # as "this session cost $0" instead of "the current model's rounds
        # are unpriced, on top of $X already spent".
        self._cost_priced = False
        self._key_ok: dict[str, bool] = {}  # provider → key available (/model picker)
        self._provider = None
        self._provider_key = None
        self._probe_providers: dict = {}   # R308: /model picker probes only
        # R254f: the side channel's own provider (see `_side_provider`),
        # cached on the same terms as the one above and never shared with it
        self._side_provider_obj = None
        self._side_provider_key = None
        self._limit_cache: dict = {}
        # R95i: keys whose limit refresh is already in flight, so a burst of
        # renders spawns ONE probe thread, not one per frame.
        self._limit_pending: set = set()
        # R96i: guards the check-then-add below. `.add()`/`.discard()` alone
        # ARE atomic under the GIL — but "if key not in pending: pending.add
        # (key)" is two operations, and two near-simultaneous callers (a UI
        # render + the classic footer, say) can both observe "not pending"
        # before either adds it, spawning two probe threads for one key. The
        # lock only wraps that check-then-add, never the network call
        # itself (which stays on the background thread, unguarded) — this
        # must never become something the UI thread can block on.
        import threading
        self._limit_pending_lock = threading.Lock()
        # R170j: same nonblocking-cache shape as _limit_cache/_limit_pending
        # above, for live_model_name() instead of live_context_limit() — the
        # /model picker used to call live_model_name() directly and
        # synchronously to label the "local" entry, which is a live /props
        # probe behind an endpoint pick; a dead/unreachable local server
        # froze picker construction for up to 4s. See
        # _live_model_name_nonblocking.
        self._live_name_cache: dict = {}
        self._live_name_pending: set = set()
        self._live_name_pending_lock = threading.Lock()
        # starting model: last one used on this machine, else the first
        # configured model that already has a usable key (never nags for a
        # key on a model nobody selected — see _default_model)
        restored = self._restore_last_model()
        # R578: whether the starting model is one the user picked on this machine (state.yaml), or only the
        # config's default. The terminal starts with no model rather than a default it never chose.
        self.model_restored = restored is not None
        self.unusable_models: dict = {}       # R580: (provider, model) -> why, from the startup check
        self.current = restored or self._default_model()

    def _default_model(self) -> dict:
        """First-ever boot (no state.yaml yet): prefer a model whose key is
        ALREADY available, so Aurora doesn't default onto e.g. a local
        server needing a key nobody's set, just because it's models[0] — the
        interactive key-prompt on send() would fire every message otherwise.
        Only falls back to the literal first entry if NONE have a key yet
        (then something has to ask, and it should be the intended default)."""
        return next((m for m in self.models if self._has_key(m.get("provider"))),
                   self.models[0] if self.models else {})

    def _restore_last_model(self) -> dict | None:
        """The entry matching state.yaml's last_model — an exact config match,
        or (for a local model with no config entry of its own, e.g. reloaded
        outside Aurora) the last provider's entry re-labelled. None when
        unknown or the key is gone."""
        st = config.load_state()
        name, pkey = st.get("last_model"), st.get("last_provider")
        if not name:
            return None
        entry = (next((m for m in self.models if m.get("model") == name and m.get("provider") == pkey), None)      # R635
                 or next((m for m in self.models if m.get("model") == name), None))
        if entry is None and pkey:
            base = next((m for m in self.models
                         if m.get("provider") == pkey), None)
            entry = dict(base, model=name) if base else None
        if entry is not None and not self._has_key(entry.get("provider")):
            return None
        return entry

    # ── model / provider ────────────────────────────────────────────────
    def _provider_for(self, model_entry: dict, interactive: bool = False):
        """Build/reuse the provider. Key resolution only prompts the human on
        the send path (interactive=True) — never from the footer/stats path.
        A provider built keyless gets rebuilt once a send can prompt."""
        pkey = model_entry.get("provider")
        rebuild = (pkey != self._provider_key
                   or (interactive and self._provider is not None
                       and not self._provider.api_key
                       and self.cfg["providers"].get(pkey, {}).get("api_key_env")))
        if rebuild:
            pcfg = dict(self.cfg["providers"].get(pkey, {}))
            env = pcfg.get("api_key_env")
            if env and not pcfg.get("api_key"):
                pcfg["api_key"] = keystore.get_key(env, interactive=interactive) or ""
            # R145b: the provider being replaced owns a dict of pooled
            # httpx.Clients, one per endpoint, each holding live keep-alive
            # sockets. Dropping the reference never closed them. R96j already
            # closes the losing racer one level down in `_client_for`, for the
            # same reason — the whole provider needs it too, or every
            # cross-provider `/model` switch strands a pool of open fds.
            _close_provider(self._provider)
            self._provider = make_provider(pkey, pcfg, self.timeout)
            self._provider_key = pkey
        return self._provider

    def probe_provider_for(self, model_entry: dict):
        """R308: a provider for READ-ONLY probes of any model entry (the
        `/model` picker's health/latency checks), that never replaces the
        turn's provider. `_provider_for` rebuilds `self._provider` whenever
        the entry's provider differs and closes the old one's pools — so a
        picker walking every model, opened mid-turn, closed the pool the
        running turn was streaming on (ReadError, then "client has been
        closed" on the retry). Same provider as the turn: reuse it (no new
        handshake). Any other: a separate, cached, keyless-if-need-be
        instance that nothing else holds."""
        pkey = model_entry.get("provider")
        if pkey is None:
            return None
        if pkey == self._provider_key and self._provider is not None:
            return self._provider
        cached = self._probe_providers.get(pkey)
        if cached is None:
            pcfg = dict(self.cfg["providers"].get(pkey, {}))
            env = pcfg.get("api_key_env")
            if env and not pcfg.get("api_key"):
                pcfg["api_key"] = keystore.get_key(env, interactive=False) or ""
            cached = self._probe_providers.setdefault(
                pkey, make_provider(pkey, pcfg, self.timeout))
        return cached

    def provider_kind(self, model_entry: dict | None = None) -> str:
        e = model_entry or self.current
        return self.cfg["providers"].get(e.get("provider"), {}).get("type", "openai")

    def list_models(self) -> list[dict]:
        return self.models

    THINK_LOG_MAX = 20_000   # R421: characters of thinking kept per record (one record per model round)

    def _thinker(self, fe):
        """R421: the provider's thinking stream, passed on to the front end and kept (capped) for the session log."""
        live = getattr(fe, "on_think", None)
        if not hasattr(self, "_thinking"):
            self._thinking, self._think_len = [], 0

        def on_think(chunk):
            room = self.THINK_LOG_MAX - self._think_len
            if room > 0 and chunk:
                self._thinking.append(chunk[:room])
            self._think_len += len(chunk or "")
            if live:
                live(chunk)
        return on_think

    def _flush_thinking(self) -> None:
        """R421: write the thinking streamed since the last flush as one `thinking` record (chars = its real size)."""
        if not getattr(self, "_thinking", None):
            return
        text = "".join(self._thinking)
        self.session.log("thinking", text=text, chars=self._think_len)
        self._thinking, self._think_len = [], 0

    def switch_model(self, model_entry: dict) -> None:
        """Switch model."""
        self.current = model_entry
        self._limit_cache = {}  # a switch can change the live n_ctx
        self.session.log("model_switch", model=model_entry.get("model"))
        # remember across restarts (per-machine state, not config.yaml)
        try:
            config.save_state_values(last_model=model_entry.get("model"),
                                     last_provider=model_entry.get("provider"))
        except Exception:
            pass  # persistence must never break a switch

    def _has_key(self, pkey: str | None) -> bool:
        pcfg = self.cfg["providers"].get(pkey, {})
        if pcfg.get("api_key"):
            return True
        env = pcfg.get("api_key_env")
        if not env:  # keyless provider (e.g. a local server) is always usable
            return True
        if pkey not in self._key_ok:
            self._key_ok[pkey] = bool(keystore.get_key(env, interactive=False))
        return self._key_ok[pkey]

    def has_key(self, pkey: str | None) -> bool:
        """Public: does this provider have a usable key right now (never
        prompts)? For the /model picker to flag an entry that WOULD trigger
        an interactive key prompt if selected."""
        return self._has_key(pkey)

    def forget_key_check(self, pkey: str | None) -> None:
        """Clear the cached has_key()/_has_key() result for one provider —
        call after storing a new key so the NEXT check picks it up instead
        of the stale cached miss (the cache exists so repeated footer/picker
        renders don't re-hit the keystore every time; storing a key is the
        one moment that cache must be invalidated)."""
        self._key_ok.pop(pkey, None)

    def add_model(self, model_id: str,
                  provider: str = "openrouter") -> tuple[dict, bool]:
        """/model add (R80): append an OpenRouter model entry to config.yaml
        and the live model list. Returns (entry, created) — created is False
        when the exact (provider, model) pair was already configured, in
        which case nothing is written."""
        existing = next((m for m in self.models
                         if m.get("model") == model_id
                         and m.get("provider") == provider), None)
        if existing is not None:
            return existing, False
        entry = {"provider": provider, "model": model_id, "tools": True}
        config.persist_model_entry(self.cfg, entry)  # self.models aliases cfg["models"]
        self.session.log("model_add", model=model_id, provider=provider)
        return entry, True

    def remove_model(self, model_id: str) -> tuple[int, dict | None]:
        """/model remove (R81): drop every config entry matching model_id
        (any provider). If the CURRENT model was removed, fall back to the
        first remaining model with a usable key (same rule as first boot).
        Returns (removed_count, new_current) — new_current is None when the
        selection didn't change, {} when nothing is left to switch to.
        Cached info in remote_context_limits.json is deliberately kept
        (harmless; a re-add gets its ctx/pricing instantly)."""
        removed = config.remove_model_entries(self.cfg, model_id)
        if not removed:
            return 0, None
        self.session.log("model_remove", model=model_id)
        if self.current.get("model") != model_id:
            return removed, None
        new = self._default_model()
        if new:
            self.switch_model(new)
        else:
            self.current = {}
        return removed, new

    def cache_enabled(self, model_entry: dict | None = None) -> bool:
        """R91: should the system prompt carry a cache breakpoint for this
        model? `runtime.prompt_cache` is the global switch; a model entry may
        opt out (or in) with its own `cache:` flag, exactly like `tools:`.

        Default per model: ON for a remote model, OFF for the `local`
        sentinel and for an Ollama provider (R223 fix) — both keep their own
        KV-cache prefix locally, there is nothing to bill and nothing to
        mark, and a structured (list-of-blocks) system message is a needless
        compatibility risk against whatever server happens to be loaded. The
        `local` sentinel used to be the only case checked here; an Ollama
        model entry (never named "local", always its own real name) fell
        through to the remote default and got the cache_control block for
        zero benefit."""
        e = model_entry or self.current
        if not self.prompt_cache:
            return False
        if "cache" in e:
            return bool(e["cache"])
        if e.get("model") == "local":
            return False
        ptype = self.cfg.get("providers", {}).get(e.get("provider"), {}).get("type")
        return ptype != "ollama"

    def _runtime_number(self, key: str, default, cast, valid, hint: str):
        """R202: read one numeric `runtime:` setting, falling back to the
        default when it is unusable.

        R200 range-checked the setters, so `/autocompact 0` is refused — but
        `config.yaml` is hand-editable and its values are read straight into
        attributes here, so a hand edit walked right past that check and
        reinstated the same broken states (a 0 threshold auto-compacts every
        turn; one above 100 disables it while the UI reports it ON).

        Never raises. A non-numeric value used to crash `Engine.__init__`
        through the bare `float()`/`int()`, i.e. a typo in an editable config
        made Aurora unstartable — and an unstartable app is a worse answer to
        a bad setting than a corrected one. Reports through
        `extension_warnings`, the surface both frontends already print at
        startup, rather than inventing a second one."""
        raw = self.runtime.get(key, default)
        try:
            val = cast(raw)
        except (TypeError, ValueError, OverflowError):
            self.extension_warnings.append(
                f"config runtime.{key}: {raw!r} is not a number — "
                f"using {default}")
            return default
        if not valid(val):
            self.extension_warnings.append(
                f"config runtime.{key}: {val:g} must be {hint} — "
                f"using {default}")
            return default
        return val

    def set_prompt_cache(self, on: bool) -> None:
        self.prompt_cache = on
        persist_runtime_value(self.cfg, "prompt_cache", on)

    def set_auto_compact(self, on: bool) -> None:
        self.auto_compact = on
        persist_runtime_value(self.cfg, "auto_compact", on)

    def set_auto_compact_threshold_pct(self, pct: float) -> None:
        """R200: range-checked. R189 made this settable from a running
        session but accepted any float and PERSISTED it, so one typo broke
        auto-compact until the user hand-edited config.yaml back:

        - `0` or negative — the gate is `stats.pct < threshold`, so it never
          returns early and auto-compact folds history on EVERY turn, even at
          5% context, burning a summarization request each time.
        - anything above 100 — `pct` can't reach it, so auto-compact never
          fires again while the UI keeps reporting it ON. A safety mechanism
          silently off is worse than one that's visibly off.

        Raised as ValueError because `/autocompact`'s handler already catches
        it for a non-numeric argument; this just gives it a real reason."""
        if not 0 < pct <= 100:
            raise ValueError(
                f"threshold must be >0 and <=100 percent (got {pct:g})")
        self.auto_compact_threshold_pct = pct
        persist_runtime_value(self.cfg, "auto_compact_threshold_pct", pct)

    def set_compact_keep_recent_tokens(self, n: int) -> None:
        """R200: must be positive. `compact_history` treats
        `keep_recent_tokens=0` as the MANUAL `/compact` sentinel meaning
        "fold the entire history" — as a persisted AUTO value that means
        every auto-compact throws away the current turn too, which is the
        opposite of what the setting is for."""
        if n <= 0:
            raise ValueError(
                f"keep must be a positive number of tokens (got {n})")
        self.compact_keep_recent_tokens = n
        persist_runtime_value(self.cfg, "compact_keep_recent_tokens", n)

    def set_model_fallback(self, on: bool) -> None:
        self.model_fallback = on
        persist_runtime_value(self.cfg, "model_fallback", on)

    def _fallback_models(self) -> list[dict]:
        """Other configured models with a usable key, in `config.yaml`'s
        `models:` order — same list `/model`'s picker walks — excluding
        whichever one is current."""
        cur = (self.current.get("provider"), self.current.get("model"))     # R658: `local` on another server is another model
        return [m for m in self.valid_models() if (m.get("provider"), m.get("model")) != cur]

    def valid_models(self) -> list[dict]:
        """Configured models whose provider has a key available (no prompt)."""
        return [m for m in self.models if self._has_key(m.get("provider"))]

    # ── the turn ────────────────────────────────────────────────────────
    def _loop(self, provider, model, cb, tools_enabled, fe):
        """The turn's loop, in the core (turncore). A core that cannot take the turn raises CoreUnavailable: nothing ran."""
        from . import turncore
        return turncore.active().run_turn(self, provider, model, cb, tools_enabled)

    def _run_turn_with_fallback(self, provider, model, cb, tools_enabled, fe):
        """R162: run the turn; on a hard provider failure and `model_fallback`
        is on, retry the SAME messages against the next configured model with
        a usable key instead of failing the turn outright. Two failure shapes
        both count: a `ProviderError` that escapes `run_turn` (R143a's
        corrective-retry path), and the more common case where `run_turn`
        catches it internally, notifies, and returns a turn that produced
        NOTHING (`len(self.messages)` unchanged — the first request never
        got a reply). A failure part-way through a multi-round turn is left
        alone: messages already grew, so the turn made real progress on the
        current model and switching underneath it would be the surprising
        move, not the safe one.

        `self.current`/`self.system` stay on the model that actually
        answered — a silent switch, same as any other `/model` pick, logged
        so `/context` shows where the turn really ran."""
        candidates = [None] + (self._fallback_models() if self.model_fallback
                               else [])
        before = len(self.messages)
        last_error: BaseException | None = None
        turn = None
        for i, entry in enumerate(candidates):
            if entry is not None:
                fe.notify(f"· {model} failed"
                         + (f" ({last_error.__class__.__name__}: {last_error})"
                            if last_error else "")
                         + f" — falling back to {entry.get('model')}")
                self.switch_model(entry)
                provider = self._provider_for(self.current, interactive=True)
                if provider is None:                    # R658: names a provider the config does not define
                    last_error = ProviderError("its provider is not in config.yaml")
                    model = entry.get("model", "")
                    if i == len(candidates) - 1:
                        raise last_error
                    continue
                provider.extra_body = {**(self.current.get("extra_body") or {}), **(getattr(self, "turn_overrides", None) or {})}
                tools_enabled = self.current.get("tools", True)     # R658: this model's, not the failed one's
                provider.on_think = self._thinker(fe)   # R421: also kept for the session log
                provider.notify = fe.notify
                provider.cache_prompt = self.cache_enabled()
                model = self.current.get("model", "")
            last = (i == len(candidates) - 1)
            try:
                turn = self._loop(provider, model, cb, tools_enabled, fe)
            except ProviderError as e:
                last_error = e
                if last:
                    raise
                continue
            if turn.cancelled:
                # R171: a user cancel (Ctrl+C / Esc) also leaves `messages`
                # unchanged, same shape as a dead provider — but it means
                # "stop", not "retry elsewhere". Falling back here would fire
                # a brand-new request against another model behind the
                # user's back, the opposite of what cancel means.
                return turn
            # R266: `turn.produced`, not `len(self.messages) > before` — a
            # mid-turn fold shrinks the list in place, so a turn that made
            # real progress (tools already ran) looked like a dead provider
            # and was re-run on another model.
            if getattr(turn, "produced", False) or len(self.messages) > before:
                return turn   # made progress — stop here, even if imperfect
            if last:
                return turn   # nothing left to fall back to
            last_error = ProviderError(
                (turn.events[-1].get("error") if turn.events else None)
                or "no reply")
        return turn

    def send(self, user_text: str, fe: Frontend, *, bootstrap: bool = False, images: list | None = None) -> None:
        """Run one user turn against the current model, streaming/prompting
        through the front end. Mutates conversation state; logs everything.
        bootstrap=True tags the logged user event so session listings can
        skip the boilerplate prompt when picking a preview line."""
        state, msg = self.budget_check()          # R340: refuse once over a cap
        if state != "ok":
            fe.notify(msg)
            if state == "stop":
                return
        if not self.current.get("model"):
            # possible since /model remove (R81) can empty the config
            fe.notify("no model selected — /model to pick one, or "
                      "/model add <url> to add one")
            return
        self._warn_if_asleep(fe)                  # R343
        provider = self._provider_for(self.current, interactive=True)
        if provider is None:                      # R658
            fe.notify(f"provider {self.current.get('provider')!r} is not in config.yaml: /model to pick another model")
            return
        # R418 (F5): a front end's one-turn overrides (the web page's temperature) go on top of the model entry's
        provider.extra_body = {**(self.current.get("extra_body") or {}), **(getattr(self, "turn_overrides", None) or {})}
        provider.on_think = self._thinker(fe)   # R421: also kept for the session log
        provider.notify = fe.notify
        provider.cache_prompt = self.cache_enabled()
        model = self.current.get("model", "")
        tools_enabled = self.current.get("tools", True)

        # R58: scan the prompt BEFORE it enters history/log — both record
        # exactly what gets decided here, so no separate log-side check.
        if self.redact_secrets:
            try:
                matches = secretscan.scan(user_text, self.secret_allowlist)
            except CoreUnavailable as e:      # R707: unscanned is unsent
                fe.notify(f"prompt not sent, it could not be checked for secrets: {e}")
                return
            if matches:
                decision = self._secret_challenge(fe, "prompt", matches,
                                                  source_text=user_text)
                if decision == "stop":
                    fe.notify("stopped: secret detected — prompt not sent")
                    return
                elif decision == "redact":
                    user_text = secretscan.redact(user_text, matches)

        # R291: the first request of a turn is otherwise never checked — the
        # folds run mid-turn from round 2 (agent.py) and at turn END. After
        # `--continue`/`/resume` (which restores the whole log: measured 1M
        # estimated tokens from a 46MB session) the very first request went
        # out over the window, and was rejected before any fold could run.
        # Here history still ends on an assistant message: a valid fold point.
        self._maybe_auto_compact(fe)
        user_msg = {"role": "user", "content": user_text}
        if images:
            user_msg["images"] = list(images)     # R381: sent to the model as image parts, never written to the log
        self.messages.append(user_msg)
        self._thinking, self._think_len = [], 0     # R421
        self.session.log("user", text=user_text, model=model,
                         **({"bootstrap": True} if bootstrap else {}),
                         **({"images": len(images)} if images else {}))
        # /diff: capture the checkpoint HEAD as it stood BEFORE this turn's
        # first mutation — must happen here, before run_turn, not after
        self.last_turn_diff_base = rewind.head(".")

        cb = agent.AgentCallbacks(
            on_text=fe.on_text,
            on_tool_start=fe.on_tool_start,
            # R133b: `output` stays truncated (a 60KB result must not be
            # written twice), so `chars` carries the REAL size — without it a
            # capped result and a 4000-char one are indistinguishable on disk.
            on_tool_result=lambda n, o: (
                fe.on_tool_result(n, o),
                self._flush_thinking(),               # R421: this round's thinking goes before its tool result
                self.session.log("tool", name=n, output=o[:4000],
                                 args=_clip_args(cb.call_args),
                                 chars=len(o),
                                 status=tools.result_status(o)),
                # R154: the result is in history now — count it now too
                self._count_tool_output(fe, len(o))),
            approve=fe.approve,
            auto_approve=lambda: self.auto_approve,   # R262
            plan_mode=lambda: self.plan_mode,         # R339
            steer=None if self.headless else self.take_steer,           # R348
            set_auto_approve=lambda on: setattr(self, "auto_approve", on),   # R348
            budget=self.budget_check,                 # R340
            spend=lambda i, o, c: self.add_spend(self._provider, self.current.get("model", ""), i, o, c),      # R712
            auto_continue=lambda: self.auto_approve and not self.headless,   # R314
            ask_continue=fe.ask_continue,
            notify=fe.notify,
            cancelled=fe.cancelled,
            # R154: routed through the engine so the context gauge tracks the
            # live number mid-turn, not just at the end; still forwards to
            # the frontend's own on_usage exactly as before
            on_usage=lambda i, o, c=0: self._live_usage(fe, i, o, c),
            # R133c: session.py has always claimed approvals were logged; they
            # never were. Every gate outcome now lands in the JSONL, including
            # the allowlisted ones that are never asked about.
            on_approval=lambda tool, decision, detail: self.session.log(
                "approval", tool=tool, decision=decision,
                **({"detail": detail} if detail else {})),
            # R47: label each pre-mutation snapshot with the causing prompt.
            # R181: ALSO snapshot the single target file (write_file/
            # edit_file/apply_patch all take `path`) regardless of whether
            # it's inside this checkpointed tree — see rewind.
            # snapshot_before_write's docstring for why the whole-tree
            # checkpoint alone isn't enough.
            # R273: a gated call with no single target path (run_command,
            # wait_until, cancel_command, mcp_*) must INVALIDATE the previous
            # per-file snapshot — `clear_last_mutation` existed for exactly
            # this and was never called, so /undo reverted an older edit
            # instead of reporting the real last change.
            checkpoint=lambda tool, args: (
                rewind.checkpoint(f"[{tool}] {user_text}"),
                rewind.snapshot_before_write(str(args["path"]))
                if args.get("path") else rewind.clear_last_mutation()),
            on_request=getattr(fe, "on_request", None),
            # R58: None (feature off) short-circuits scanning in the agent loop
            secret_challenge=(lambda ctx, m, source_text="":
                              self._secret_challenge(fe, ctx, m, source_text=source_text))
                              if self.redact_secrets else None,
            secret_allowlist=self.secret_allowlist,
            secret_session_keep=self.secret_session_keep,
        )
        before = len(self.messages)
        try:
            turn = self._run_turn_with_fallback(
                provider, model, cb, tools_enabled, fe)
        except BaseException:
            # R143a: `run_turn` deliberately lets some exceptions out — a
            # ProviderError raised by the corrective retry INSIDE `except
            # MalformedToolCall` (the outer handler can't see it), and the
            # bare re-raise when tools are already degraded. Those skipped
            # the dangling-user-message cleanup below, leaving `messages`
            # ending on a `user` entry; the next send appended a second one,
            # and two consecutive user turns is exactly what R44/R95e/R128
            # all exist to prevent — most APIs reject the request outright,
            # one turn away from the cause.
            if self.messages and self.messages[-1] is user_msg:
                self.messages.pop()
            raise
        # R267: R162 may have switched models mid-send — attribute the
        # record (tokens, cost basis, latency) to the model that answered,
        # not the one that failed.
        model = self.current.get("model", model)
        # R95e: did this turn actually produce anything? The user message is
        # popped below when it didn't, which leaves messages[-1] pointing at
        # the PREVIOUS turn's assistant reply — logging that as a fresh
        # `assistant` event re-records an old answer, inflating /cost's turn
        # count (R92) and duplicating it in the markdown export.
        # R266: the flag the loop sets, not a length comparison a mid-turn
        # fold defeats (see `_run_turn_with_fallback`).
        produced = bool(getattr(turn, "produced", False)) \
            or len(self.messages) > before

        # a turn that produced NOTHING (provider error / interrupt before any
        # assistant output) leaves the user message dangling — the next send
        # would then stack two consecutive user turns, which most chat APIs
        # reject. The prompt stays in the session log; retyping re-sends it
        # cleanly.
        if self.messages and self.messages[-1] is user_msg:
            self.messages.pop()

        # token/cost accounting for the footer. A turn that errored before
        # any request completed reports 0/0 — keep the previous gauge value
        # rather than showing "ctx 0" while the (popped-user-msg) history
        # still holds the earlier conversation
        # ...and it is the LAST request's prompt + the LAST reply, never the
        # summed output: each earlier round's reply is already inside the
        # next round's prompt, so summing them overstates the gauge on every
        # multi-tool turn (R90d). turn.output_tokens (the sum) stays the
        # basis for COST below — that really is billed per round.
        if turn.input_tokens or turn.output_tokens:
            self._used = turn.input_tokens + turn.last_output_tokens
        self._gen_tokens += turn.gen_tokens
        self._gen_secs += turn.gen_secs
        # R163: cost is now accrued LIVE, per round, inside `_live_usage` —
        # no end-of-turn addition here (it would double-count what streaming
        # already added; see `_live_usage`'s docstring for why the two are
        # mathematically the same total, not just close).
        # capture the final assistant text for /copy + session log
        if not produced:
            self._flush_thinking()   # R421: a cancelled turn's thinking is still what the model thought
            return   # nothing to log — see R95e above
        # R143b: on every early-return path (`_flush()` then `return turn` —
        # iteration cap, "stop" at the approval gate, interrupt, secret-stop)
        # the LAST message is a `tool` result, not the reply. `_assistant_text`
        # happily returns its string content, so the session recorded
        # `assistant text="[skipped: user stopped the turn]"` — the skip
        # marker shown as the model's answer, in the markdown export and,
        # worse, replayed as a real assistant message by `--continue`.
        # Take the last actual ASSISTANT message instead (on a normal turn
        # that IS `messages[-1]`, so nothing changes); the record is still
        # written, because the tokens were really spent and /cost reads it.
        last = next((m for m in reversed(self.messages)
                     if m.get("role") == "assistant"), {})
        text = _assistant_text(last)
        self._flush_thinking()
        self.session.log("assistant", text=text, model=model,
                         input_tokens=turn.input_tokens,
                         output_tokens=turn.output_tokens,
                         # what /cost reads (R92): billed_input is the real
                         # cost basis for a multi-iteration turn, input_tokens
                         # alone is only the last round's prompt
                         billed_input=turn.billed_input,
                         cached_input=turn.cached_input,
                         # R133a: a SUBSET of output_tokens, never additive.
                         # reasoning_chars is the streamed fallback for
                         # backends that report no reasoning_tokens.
                         reasoning_tokens=turn.reasoning_tokens,
                         reasoning_chars=turn.reasoning_chars,
                         # /model picker (feature request, 2026-07-27): the
                         # last successful request's wall time this turn —
                         # session.last_latency_by_model() reads it back so
                         # the picker can show "how fast is this model right
                         # now" without a live probe.
                         latency_s=round(turn.last_request_latency, 3),
                         degraded=turn.degraded,
                         # R171: `provider.extra_body` is a plain mutable
                         # attribute on a shared provider object — a
                         # `tools.set_extensions` runner holding a reference
                         # to `engine` can mutate it for a LATER turn with no
                         # trace anywhere. Logging the keys (not values, which
                         # could carry secrets) at least makes an
                         # extension-injected payload visible after the fact.
                         extra_body_keys=sorted(self._provider.extra_body)
                         if getattr(self._provider, "extra_body", None)
                         else [])
        self._maybe_auto_compact(fe)

    def add_steer(self, text: str) -> None:
        """R348: queue a line typed mid-turn for the running turn to read."""
        with self._steer_lock:
            self._steer_notes.append(text)

    def take_steer(self) -> list[str]:
        with self._steer_lock:
            out, self._steer_notes = self._steer_notes, []
        return out

    def quick_ask(self, user_text: str, on_text, cancel=None) -> str:
        """R253: answer a question against the CURRENT conversation without
        joining it — one provider call, no tools, nothing appended to
        `self.messages`.

        This is what the TUI runs when a prompt is typed while a turn is
        already in flight ("are you there?" while a 182s `run_command`
        blocks). It exists because the obvious alternative — a second real
        turn — would put two writers on `self.messages`, and ARCHITECTURE §6's
        entire lock-free design rests on that list having exactly one (the
        worker thread). So this reads a SNAPSHOT and writes nothing back:
        the running turn can append to `self.messages` while this call is
        in flight and neither sees the other.

        The trade, stated plainly: it can answer, it cannot act. No tools,
        and the exchange is not in history, so the model won't remember it
        next turn. That is the price of not needing a lock.

        Spend is real, so it is accounted for: `self._cost` is accrued the
        same way `_live_usage` does it, and both halves are written to the
        session log under their own `side_ask`/`side_answer` event names —
        distinct from `user`/`assistant` so `/cost`'s turn counting, the
        cost tree and the markdown export don't read a side exchange as a
        turn that never happened. `self._used` is deliberately NOT touched:
        the context gauge tracks the real conversation, which this is not
        part of.
        """
        model = self.current.get("model", "")
        if not model:
            return "[no model selected — /model to pick one]"
        # NOT `_provider_for`: that returns the ONE cached provider the
        # running turn is using, and a provider carries plain mutable
        # attributes (`on_think`, `extra_body`, `cache_prompt`, `notify`)
        # that `send()` sets per turn. Reusing it would mean either
        # inheriting the live turn's callbacks — a side answer's reasoning
        # streaming into the main turn's think row — or writing them from
        # this thread, which changes a request already in flight. A short
        # lived instance of its own has neither problem; it is closed below,
        # since each one owns a pool of keep-alive sockets (R145b).
        # one snapshot of the model entry: `switch_model` runs on the worker
        # thread and can replace `self.current` between any two reads here,
        # which would otherwise mix one model's provider with another's
        # extra_body or cache setting.
        entry = self.current
        provider = self._side_provider(entry)
        if provider is None:
            return "[no provider configured for the current model]"
        # R254g: R58's gate, which the side path originally skipped outright
        # — a mid-turn question carrying a token was sent to the provider in
        # cleartext AND written to the session log, with redaction ON.
        # Verified, not theorised: a `ghp_…` in "does this token still work?"
        # leaked both ways.
        #
        # It REFUSES rather than challenging. The challenge is interactive,
        # and this path by definition may not own the input line (the running
        # turn does), so there is nobody to ask — and the two fallbacks are
        # both wrong: prompting anyway deadlocks or steals the turn's gate,
        # and silently redacting changes what was asked without saying so.
        # Fail closed, name the kind (never the value — `preview`'s whole
        # job), and point at the path that CAN run the challenge.
        if self.redact_secrets:
            try:
                matches = secretscan.scan(user_text, self.secret_allowlist)
            except CoreUnavailable as e:
                return f"[not sent — it could not be checked for secrets: {e}]"
            if matches:
                return (f"[not sent — {secretscan.preview(matches)} detected. "
                        "A side question can't run the secret challenge: that "
                        "needs the input line, which the running turn owns. "
                        "Send it as a normal prompt once the turn ends.]")
        state, why = self.budget_check(quiet=True)       # R712: refused over a cap, as a turn is
        if state == "stop":
            return f"[not sent — {why}]"
        # a snapshot, taken once: `list()` copies the references, so a
        # concurrent `append` from the worker thread can't change what this
        # request sends, and nothing here can change what that turn sees.
        messages = list(self.messages) + [{"role": "user", "content": user_text}]
        self.session.log("side_ask", text=user_text, model=model)
        try:
            sent = len(self.system) + sum(len(str(m.get("content") or "")) for m in messages)
            expect = provider.cost(model, sent // 4, 0) if hasattr(provider, "cost") else 0.0
            with _SPEND_LOCK:
                self._reserved += expect                 # R720: the running turn sees what this will cost
            thought: list[str] = []
            provider.on_think = thought.append           # counted, not shown
            try:
                result = provider.turn(model, messages, self.system, [], on_text,
                                       cancel or (lambda: False))
                # R658: a side question counts against the daily limit
                self.add_spend(provider, model, *usage_of(result, sent, sum(map(len, thought))))
            finally:
                provider.on_think = None
                with _SPEND_LOCK:
                    self._reserved -= expect
            self.session.log("side_answer", text=result.text, model=model,
                             input_tokens=result.input_tokens,
                             output_tokens=result.output_tokens,
                             cached_input=result.cached_input_tokens)
            return result.text
        finally:
            # R254f: NOT closed here any more — it is cached and reused (see
            # `_side_provider`); it is closed when the provider changes.
            pass

    def _side_provider(self, entry: dict | None = None):
        """R253: the provider instance `quick_ask` uses — separate from the
        turn's, because a provider carries per-turn mutable attributes (see
        `quick_ask`), and deliberately NON-interactive: a missing key must
        not open a prompt from the side channel, which does not own the
        input line.

        R254f: **cached and reused**, keyed on the provider, exactly the way
        `_provider_for` caches the turn's. Building one per call looked
        harmless and was not: a fresh instance has an empty endpoint cache,
        so `pick_endpoint` re-probes on every question, and a fresh pooled
        client means a new TCP (and for a remote provider, TLS) handshake
        for the probe AND the request. R95h removed exactly that cost from
        probing — `_probe` reuses the pooled client precisely because "a
        fresh client, and so a fresh TCP+TLS handshake, is most of what a
        probe costs" — and building per call quietly reintroduced it one
        layer up. Only the side worker thread touches this instance, so the
        attributes below are not raced the way the shared one's would be.

        Called from the side worker thread only.
        """
        entry = entry if entry is not None else self.current
        pkey = entry.get("provider")
        if pkey != self._side_provider_key or self._side_provider_obj is None:
            # R145b: each instance owns a pool of keep-alive sockets; the one
            # being replaced has to be closed or the fds are stranded.
            _close_provider(self._side_provider_obj)
            pcfg = dict(self.cfg["providers"].get(pkey, {}))
            env = pcfg.get("api_key_env")
            if env and not pcfg.get("api_key"):
                pcfg["api_key"] = keystore.get_key(env, interactive=False) or ""
            self._side_provider_obj = make_provider(pkey, pcfg, self.timeout)
            self._side_provider_key = pkey
        provider = self._side_provider_obj
        if provider is not None:
            # re-applied per call: `extra_body` belongs to the MODEL entry,
            # which can change without the provider changing
            provider.extra_body = entry.get("extra_body") or {}
            provider.on_think = None      # no live thinking stream: the think
            # row on screen belongs to the running turn, not to this
            provider.notify = lambda _m: None
            # R254e: was hardcoded False. That is not "neutral" — it drops the
            # `cache_control` breakpoint off the system prompt, so a long
            # system prompt gets billed at
            # full rate on EVERY mid-turn question, on exactly the models
            # where that prompt is largest. It reads the same switch `send()`
            # does; the text is byte-identical, so the side request hits the
            # prefix the turn already paid to cache.
            provider.cache_prompt = self.cache_enabled(entry)
        return provider

    def _live_usage(self, fe: Frontend, input_tokens: int,
                    output_tokens: int, cached_tokens: int = 0) -> None:
        """R154 (task 1): move the context gauge to the REAL number as each
        round reports it, instead of once when the whole turn is over.

        The gauge read `self._used`, which was assigned in exactly one place
        — after `run_turn` returned. So for the entire duration of a
        tool-heavy turn the status bar showed the size of the PREVIOUS turn's
        prompt while the live context climbed past it, and the first sign of
        trouble was the provider rejecting the request. Same basis as the
        end-of-turn assignment (this round's prompt + this round's reply, not
        the summed output — each earlier reply is already inside the next
        round's prompt, R90d), so the number the user watches during a turn
        and the number left behind after it agree.

        The `or` guard matters: a provider that reports no usage for a round
        must not blank a gauge that was correct — keep the last real value.

        R163: `self._cost` is accrued HERE too, per round, instead of once
        at the end of `send()` — the same move R154 made for `self._used`,
        for the same reason (a tool-heavy turn ran the whole request before
        the user saw a dollar figure move). Summing `provider.cost(round_in,
        round_out)` across every round equals `provider.cost(sum_in,
        sum_out)` — pricing is linear in tokens (`openai_compat.py`'s
        `cost()`) — so this is the exact same total the old end-of-turn line
        computed via `turn.billed_input`/`turn.output_tokens`, just visible
        as it happens instead of only after.

        R192 kept that invariant: cache reads add a THIRD linear term
        (`turn.cached_input` sums the same per-round numbers passed here), so
        per-round summing still equals the whole-turn figure. It matters that
        the split is applied per round rather than to the turn total — the
        first round of a turn is usually a cache MISS and later ones hits, and
        only the per-round numbers know which was which."""
        if input_tokens or output_tokens:
            self._used = input_tokens + output_tokens
            self.add_spend(self._provider, self.current.get("model", ""), input_tokens, output_tokens, cached_tokens)
        on_usage = getattr(fe, "on_usage", None)
        if on_usage is not None:
            on_usage(input_tokens, output_tokens)

    _ASLEEP_RECHECK_S = 30.0

    def wake_model(self) -> tuple[bool, str]:
        """R426: load an idle-unloaded local model now instead of on the next message. An idle manager wakes
        llama-server only on a completion request (not on /props or /v1/models), so this sends a one-token
        completion, then reads the loaded model's name so the status shows it at once. A remote model has
        nothing to wake. Returns (loaded, what to tell the user)."""
        import time
        from .providers.base import side_completion
        if self.current.get("model") != "local":
            return True, "a remote model needs no waking"
        provider = self._provider_for(self.current, interactive=False)
        if provider is None:
            return False, "the model's provider is not in config.yaml"
        prev = getattr(provider, "extra_body", None)
        provider.extra_body = {**(self.current.get("extra_body") or {}), "max_tokens": 1}
        try:
            side_completion(provider, "local", "hi")
        except Exception as e:
            return False, f"the model did not wake: {e}"
        finally:
            provider.extra_body = prev
        try:
            name = provider.live_model_name()
        except Exception:
            name = None
        self._live_name_cache[self._provider_key] = (name, time.time())
        return bool(name), ("awake: " + str(name).split("/")[-1]) if name else "asked it to wake; not loaded yet"

    def _warn_if_asleep(self, fe: Frontend) -> None:
        """R343: an idle-unloaded local server (the model manager's idle manager answers
        `/props` with `sleeping: true`) loads the model on the first request, so
        the reply is slow with no explanation. Say so before sending. Probed with
        a short deadline and at most once per `_ASLEEP_RECHECK_S` while healthy,
        so an awake server costs nothing."""
        import time
        if self.current.get("model") != "local":
            return
        last = getattr(self, "_asleep_checked_at", 0.0)
        lh = self.last_health or {}
        if time.monotonic() - last < self._ASLEEP_RECHECK_S and not (
                lh.get("model") == "local" and str(lh.get("detail", "")).startswith("asleep")):
            return
        self._asleep_checked_at = time.monotonic()
        try:
            h = self.provider_health(timeout=1.5)
        except Exception:
            return
        if h.get("ok") and str(h.get("detail", "")).startswith("asleep"):
            fe.notify("the local model is asleep (idle-unloaded) — waking it "
                      "now; this first reply can take a minute")

    # ── spend caps (R340) ───────────────────────────────────────────────
    def _ledger_path(self):
        return aurora_home() / "spend.json"

    def add_spend(self, provider, model: str, input_tokens: int, output_tokens: int, cached: int = 0) -> None:
        """R712: the one place a reply's usage becomes money, from any thread."""
        if not (input_tokens or output_tokens) or not hasattr(provider, "cost"):
            return
        delta = provider.cost(model, input_tokens, output_tokens, cached)
        with _SPEND_LOCK:
            self._cost += delta
            if getattr(provider, "has_pricing", None) and provider.has_pricing(model):
                self._cost_priced = True
        self._ledger_add(delta)                   # R340

    def _ledger_unreadable(self) -> bool:
        """R712: there is a ledger and it does not say what was spent."""
        import json
        try:
            return not isinstance(json.loads(self._ledger_path().read_text(encoding="utf-8")), dict)
        except FileNotFoundError:
            return False
        except (OSError, ValueError):
            return True

    def _ledger(self) -> dict:
        import json
        import math
        try:
            d = json.loads(self._ledger_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        # R530: anything but {day: number} reads as empty, never an AttributeError in the budget check
        return {k: v for k, v in d.items() if isinstance(k, str) and isinstance(v, (int, float)) and math.isfinite(v) and v >= 0} if isinstance(d, dict) else {}

    def spent_today(self) -> float:
        import datetime
        day = datetime.date.today().isoformat()
        return float(self._ledger().get(day, 0.0)) + self._unwritten.get(day, 0.0)

    def _ledger_add(self, delta: float) -> None:
        import datetime
        import json
        if delta <= 0:
            return
        # R530: the terminal and the web page add to the same ledger; read, add and write under one file lock, so
        # neither loses the other's spending (the daily cap counted less than was spent)
        from .paths import file_lock
        with file_lock(self._ledger_path()):
            led = self._ledger()
            day = datetime.date.today().isoformat()
            led = {k: v for k, v in led.items() if k >= (
                datetime.date.today() - datetime.timedelta(days=60)).isoformat()}
            led[day] = round(float(led.get(day, 0.0)) + delta, 6)
            try:
                if self.daily_budget > 0 and self._ledger_unreadable():
                    raise OSError("unreadable")      # R712: never replaced by one that forgets what was spent
                write_text_atomic(self._ledger_path(), json.dumps(led))
            except OSError:                          # R712: what could not be written still counts, in this process
                self._unwritten[day] = self._unwritten.get(day, 0.0) + delta

    def set_daily_budget(self, usd: float) -> None:
        self.daily_budget = max(0.0, usd)
        self._budget_warned.discard("day")
        persist_runtime_value(self.cfg, "daily_budget_usd", self.daily_budget)

    def set_session_budget(self, usd: float) -> None:
        self.session_budget = max(0.0, usd)
        self._budget_warned.discard("session")

    def budget_check(self, quiet: bool = False) -> tuple[str, str]:
        """R340: ("ok"|"warn"|"stop", message). Stop at 100% of either cap,
        warn once per cap at 80%. `quiet` (a side request) leaves the warning for the next turn."""
        worst = ("ok", "")
        if self.daily_budget > 0 and self._ledger_unreadable():
            return ("stop", f"stopped: the daily spend limit cannot be checked: {self._ledger_path()} is unreadable — "
                            "repair or remove it")
        if self.session_budget <= 0 and self.daily_budget <= 0:
            return worst
        ahead = max(0.0, self._reserved) + self._next_prompt_cost()
        for key, label, spent, cap in (
                ("session", "session", self._cost, self.session_budget),
                ("day", "daily", self.spent_today(), self.daily_budget)):
            if cap <= 0:
                continue
            if spent >= cap:
                return ("stop", f"stopped: {label} spend limit ${cap:.2f} reached "
                                f"(${spent:.2f} spent) — /budget to change it")
            if spent + ahead > cap:          # R720: the next request's prompt alone would pass it
                return ("stop", f"stopped: the next request would pass the {label} spend limit ${cap:.2f} "
                                f"(${spent:.2f} spent) — /budget to change it")
            if spent >= 0.8 * cap and not quiet and key not in self._budget_warned:
                self._budget_warned.add(key)
                worst = ("warn", f"⚠ {spent / cap * 100:.0f}% of the {label} "
                                 f"spend limit (${spent:.2f} of ${cap:.2f})")
        return worst

    def _next_prompt_cost(self) -> float:
        """R720: what the next request costs at least: the context as it is, at the cache price."""
        provider, used = self._provider, self._used
        if not used or not hasattr(provider, "cost"):
            return 0.0
        try:
            return float(provider.cost(self.current.get("model", ""), used, 0, used))
        except (TypeError, ValueError):
            return 0.0

    def _count_tool_output(self, fe: Frontend, chars: int) -> None:
        """R154 (task 1, second half): a tool result enters history NOW but
        is only *measured* by the provider on the next round's prompt. A
        single 60KB result (`tools.TOOL_OUTPUT_LIMIT`) is ~15k tokens that
        the gauge, and therefore the auto-compact check, could not see until
        after the request carrying it had already been built and rejected.

        Estimated, not authoritative — it's replaced by the provider's real
        count on the next `_live_usage`. Erring high is the useful direction:
        it makes the fold happen a round early rather than a round late."""
        self._used += tokens.estimate_tokens_from_chars(chars)
        invalidate = getattr(fe, "invalidate_status", None)
        if invalidate is not None:
            invalidate()


    def _maybe_auto_compact(self, fe: Frontend) -> None:
        """R118: fold older history once usage crosses
        `auto_compact_threshold_pct` — deliberately above the manual ">80%"
        hint's threshold, so a user who acts on that hint never even notices
        this firing; it's the safety net for the session that keeps going
        past it. `context_stats()` never blocks (R95i): `limit == 0` just
        means the real limit isn't known yet, so this quietly no-ops rather
        than guessing."""
        if not self.auto_compact:
            return
        stats = self.context_stats()
        if not stats.limit or stats.pct < self.auto_compact_threshold_pct:
            return
        folded = self._auto_fold(fe, stats.pct)
        if folded:
            fe.notify(f"auto-compact: folded {folded} older message(s) — "
                     f"context was at {stats.pct:.0f}%")

    def _auto_fold(self, fe: Frontend, pct: float) -> int:
        """R654: auto-compact's fold. Returns the number of messages folded
        into a SUMMARY (0 otherwise, with its own notice when that is news)."""
        try:
            n = self.compact_history(
                keep_recent_tokens=self.compact_keep_recent_tokens, notify=fe.notify,
                cancel=getattr(fe, "cancelled", None),
                require_summary=pct < _COMPACT_CLIP_ABOVE_PCT)
        except CompactFailed:
            fe.notify("auto-compact: the model gave no summary — nothing was removed "
                      f"(older messages are cut short only from {_COMPACT_CLIP_ABOVE_PCT}% full)")
            return 0
        if n and not self._fold_summarized:
            fe.notify(f"auto-compact: the model gave no summary — context was at {pct:.0f}%, so "
                      f"{n} older message(s) were cut short to make the next request fit")
            return 0
        return n

    def last_response(self) -> str:
        for m in reversed(self.messages):
            if m.get("role") == "assistant":
                return _assistant_text(m)
        return ""

    def last_turn_messages(self) -> list[dict]:
        """R256: every message of the LAST turn — everything after the most
        recent `user` entry, in order.

        `last_response()` returns only the final assistant message, which is
        the right answer for `/copy` (one reply) and the wrong one for
        `/copy-last`, whose job is the whole turn. A turn that used tools is
        a chain — narration, tool call, narration, tool call, final answer —
        and on a long one the substantive reply is usually an INTERMEDIATE
        message, with the last being a short wrap-up. Reported live: a turn
        that "went back and forth" copied as the prompt and one reply.

        Returns the raw messages so the caller decides what to render from
        them (`ui._raw_last_response_text` omits tool RESULTS — one can be
        60KB, and the clipboard is not where that belongs)."""
        for i in range(len(self.messages) - 1, -1, -1):
            if self.messages[i].get("role") == "user":
                return self.messages[i + 1:]
        return list(self.messages)

    def last_turn_final_reply(self) -> str:
        """R256: the last thing the model actually SAID — the final assistant
        message that carries text.

        Not `last_response()`, which returns the final assistant message even
        when that message is a tool call with no content: a turn stopped at
        the approval gate, or capped on iterations, ends exactly that way, and
        `/copy` then copies an empty string for a turn the user watched
        happen. Scans back past those to the last one with something in it.
        Scoped to the last turn, so it never silently reaches into the
        previous one when this turn produced no text at all."""
        for msg in reversed(self.last_turn_messages()):
            if msg.get("role") != "assistant":
                continue
            text = _assistant_text(msg).strip()
            if text:
                return text
        return ""

    def last_prompt(self) -> str:
        """The user text that started the last turn — R124's `/copy-last`
        includes it alongside thinking + the response. A "user" message's
        `content` is always a plain string here (never the tool_calls shape
        assistant messages can have), so no `_assistant_text`-style
        unwrapping is needed."""
        for m in reversed(self.messages):
            if m.get("role") == "user":
                content = m.get("content")
                return content if isinstance(content, str) else ""
        return ""

    def nth_response(self, n: int) -> str:
        seen = [_assistant_text(m) for m in self.messages if m.get("role") == "assistant"]
        return seen[-n] if 0 < n <= len(seen) else ""

    # ── context management ──────────────────────────────────────────────
    def tokens_per_second(self) -> float | None:
        """R352: average generation speed this session, or None until at
        least a second of streaming has been measured."""
        if self._gen_secs < 1.0 or not self._gen_tokens:
            return None
        return self._gen_tokens / self._gen_secs

    def context_stats(self) -> ContextStats:
        model = self.current.get("model", "")
        if not model:
            # no model configured (possible after /model remove of the last
            # entry, R81) — don't build a keyless, URL-less provider on every
            # status render just to ask it for a limit it can't know (R90g)
            return ContextStats("", self._used, 0, self._cost, self.session.id,
                                compactions=self.compactions)
        provider = self._provider_for(self.current)
        limit = self._context_limit_nonblocking(provider, model)
        known = (bool(getattr(provider, "has_pricing", None))
                and provider.has_pricing(model)) or self._cost_priced
        # nonblocking by construction (see `_live_model_name_nonblocking`) —
        # this runs on the render path, once per status repaint
        live = (self._live_model_name_nonblocking(provider)
                if model == "local" else None)
        return ContextStats(model, self._used, limit, self._cost,
                            self.session.id, compactions=self.compactions,
                            cost_known=known, local_model=live,
                            tok_per_s=self.tokens_per_second())

    def _context_limit_nonblocking(self, provider, model: str) -> int:
        """The context limit for the gauge, WITHOUT ever blocking the caller
        (R95i).

        `context_stats()` is called by the TUI's `status()` — i.e. on the UI
        event-loop thread, on every render. For the `local` model the limit
        lookup is a live `/props` call behind an endpoint probe, so a backend
        that is down froze the whole app for ~6s each time the cache expired.
        `live_context_limit` already carried a comment about this class of
        freeze; only the remote half had been fixed.

        So: serve the cache immediately and refresh it on a daemon thread.
        The 120s TTL is unchanged (the server can be reloaded with a
        different ctx outside Aurora, so a live n_ctx must not be cached
        forever) — only the waiting moved off the render path. A failed
        refresh caches the static fallback, so a down backend backs off for
        the TTL instead of spawning a probe per render.
        """
        import threading
        import time as _time
        key = (self._provider_key, model)
        cached = self._limit_cache.get(key)
        if cached and _time.time() - cached[1] < 120:
            return cached[0]

        with self._limit_pending_lock:
            already_pending = key in self._limit_pending
            if not already_pending:
                self._limit_pending.add(key)

        if not already_pending:

            def _refresh() -> None:
                try:
                    live = provider.context_limit(model)
                except Exception:
                    live = 0
                try:
                    fallback = provider.static_context_limit(model)
                except Exception:
                    fallback = 0
                self._limit_cache[key] = (live or fallback or 128_000,
                                          _time.time())
                self._limit_pending.discard(key)

            threading.Thread(target=_refresh, daemon=True).start()

        if cached:
            return cached[0]   # stale beats blocking
        try:
            return provider.static_context_limit(model)
        except Exception:
            return 128_000

    def refresh_live_state(self) -> None:
        """R384: re-read "what is loaded" now, blocking, and overwrite both caches.
        A turn that just woke an idle-unloaded server leaves a cached "nothing loaded"
        (up to 120s old) that the page then shows next to a finished reply. Called
        off the render path, at turn end only, and only for the local model."""
        import time as _time
        if self.current.get("model") != "local":
            return
        provider = self._provider_for(self.current)
        key = (self._provider_key, "local")
        try:
            name = provider.live_model_name() if hasattr(provider, "live_model_name") else None
        except Exception:
            name = None
        self._live_name_cache[self._provider_key] = (name, _time.time())
        try:
            live = provider.context_limit("local")
        except Exception:
            live = 0
        if live:
            self._limit_cache[key] = (live, _time.time())

    def refresh_live_name(self, provider, pkey=None) -> str | None:
        """Blocking re-read of what `provider` has loaded, written to the
        per-provider name cache. The `/model` picker calls this (bounded, off
        the UI thread) each time it opens, so its labels are never up to 120s
        stale. `pkey` defaults to the current provider's key."""
        import time as _time
        if not hasattr(provider, "live_model_name"):
            return None
        key = pkey if pkey is not None else self._provider_key
        try:
            name = provider.live_model_name()
        except Exception:
            name = None
        self._live_name_cache[key] = (name, _time.time())
        return name

    def _live_model_name_nonblocking(self, provider, pkey=None) -> str | None:
        """R170j: same nonblocking-cache shape as `_context_limit_nonblocking`
        above, for `live_model_name()` — the `/model` picker used to call it
        directly and synchronously to label the "local" entry, which is a
        live `/props` call behind an endpoint pick. A dead/unreachable local
        server made every `/props` GET wait out its own 4s timeout, freezing
        picker construction before the menu could even render. Serves the
        cache immediately (`None` on the very first call, same as before —
        the picker just shows "local" with no live name that one time) and
        refreshes on a daemon thread; TTL matches `_limit_cache`'s 120s
        since both track the same "is the local server up, and what's
        loaded" fact."""
        import threading
        import time as _time
        if not hasattr(provider, "live_model_name"):
            return None
        # keyed by the provider actually probed (the picker passes each row's
        # own), NOT always the current one — else every local row showed the
        # current provider's loaded model
        key = pkey if pkey is not None else self._provider_key
        cached = self._live_name_cache.get(key)
        if cached and _time.time() - cached[1] < 120:
            return cached[0]

        with self._live_name_pending_lock:
            already_pending = key in self._live_name_pending
            if not already_pending:
                self._live_name_pending.add(key)

        if not already_pending:

            def _refresh() -> None:
                try:
                    name = provider.live_model_name()
                except Exception:
                    name = None
                self._live_name_cache[key] = (name, _time.time())
                self._live_name_pending.discard(key)

            threading.Thread(target=_refresh, daemon=True).start()

        return cached[0] if cached else None

    def clear(self, forget: bool = True) -> None:
        self.messages = []
        self._used = 0
        # R658: `forget` says resume must not bring back what came before. False when the log is only being left
        # behind (the web's New Chat), whose chat has to resume whole.
        self.session.log("clear", **({"forget": True} if forget else {}))

    def reset(self, cwd: str = ".", forget: bool = True) -> None:
        """/reset: wipe history and restore the bare base system prompt.
        Any project knowledge (e.g. a bootstrap prompt) must be reintroduced
        explicitly — the UI offers to re-run /bootstrap after."""
        self.clear(forget)
        self.system = _base_system()
        self.session.log("reset")

    def compact_history(self, keep_recent_tokens: int = 0, notify=None, cancel=None,
                        require_summary: bool = False) -> int:
        """/compact (R14) and auto-compact (R118): summarize OLDER history
        with the CURRENT model and carry only the summary — a flatten barely
        shrinks anything, so it is the fallback, not the mechanism.

        `notify`, if given, is wired onto the summarization request's
        provider (R171m) so a connection retry during this request is
        visible the same way a normal turn's retry is — this call site was
        missed when `provider.notify` was introduced, so a retry here
        stayed silent. Every caller now passes `fe.notify`; `None` stays a
        safe default since the provider's own default is `None`.

        `keep_recent_tokens=0` (the manual `/compact` default, unchanged
        behavior): fold the ENTIRE history — a deliberate "start fresh from
        a summary" action, not a trim.

        `keep_recent_tokens > 0` (auto-compact): fold only messages old
        enough to fall outside that budget, via `compact.cut_index` — auto-
        compact fires mid-session without being asked, so losing fidelity on
        the turns you're most likely still actively using would defeat the
        point; only the recent-tail turns are excluded from what's already
        the fallback path.

        `require_summary` (R646): with no summary from the model, raise
        `CompactFailed` and change nothing, instead of the clipped flatten.

        Returns messages folded away (0 if nothing needed folding)."""
        if not self.messages:
            return 0
        state, why = self.budget_check(quiet=True)       # R712
        if state == "stop":
            raise CompactFailed(why)
        # R706: the core cuts, summarizes and splices; it also writes the `compact` record through the session
        from . import turncore
        try:
            provider = self._provider_for(self.current)
            if provider is None:
                raise CompactFailed("no model is configured")
            model = self.current.get("model", "")
            done = turncore.active().compact(self, provider, model, self._context_limit_nonblocking(provider, model) or 0,
                                             keep_recent_tokens, require_summary, notify, cancel)
        except CompactFailed:
            raise
        except Exception as e:                # no key, no core, …: the history is untouched
            raise CompactFailed(str(e) or type(e).__name__) from e
        if done["failure"]:
            raise CompactFailed(done["failure"])
        if not done["folded"]:
            return 0
        self._fold_summarized = bool(done["summarized"])
        self._used = int(done["used"] or 0)
        self.compactions += 1
        return done["folded"]

    def provider_health(self, timeout: float = 4.0) -> dict:
        """Live health of the current model's backend, hard-bounded to
        `timeout` seconds. Both TUI and classic UI call this synchronously
        at startup, before anything is on screen — a socket/DNS stall deep
        in httpx (seen with certain LAN+VPN routing combos) can hang past
        its own per-request timeouts, and that must never freeze the whole
        app before it's even rendered once. The probing thread is abandoned
        (daemon) if it doesn't return in time; startup proceeds regardless."""
        import threading
        result: dict = {}

        def _run():
            result["h"] = self._provider_health_uncached()

        th = threading.Thread(target=_run, daemon=True)
        th.start()
        th.join(timeout)
        if "h" in result:
            h = result["h"]
        else:
            h = {"ok": False,
                 "detail": f"health check timed out after {timeout:.0f}s "
                           "(startup not blocked)"}
        # R330: remember the last probe so the status bar can flag a dead model
        self.last_health = {**h, "model": self.current.get("model")}
        return h

    def _provider_health_uncached(self) -> dict:
        provider = self._provider_for(self.current)
        # R215: `_provider_for` returns None when no model is configured —
        # reachable via `/model remove` of the last entry (R81), or a
        # `models: []` config. `context_stats` already guards this exact
        # case; this path did not, so the startup health probe died with an
        # AttributeError on its own daemon thread and dumped a traceback to
        # stderr before the banner. Nothing caught it because nothing was
        # meant to: the probe is fire-and-forget.
        if provider is None:
            # R216: two DIFFERENT causes reach here, and R215 reported both as
            # "no model configured" — which the banner rendered beside the
            # model's own name as `model v/m  ✘ no model configured`, a line
            # that contradicts itself. `make_provider` also returns None when a
            # model names a `provider:` the config doesn't define.
            if not self.current.get("model"):
                return {"ok": False, "detail": ("no model selected — /model to pick one" if self.models
                                                else "no model configured")}
            missing = self.current.get("provider")
            return {"ok": False,
                    "detail": f"provider {missing!r} not in config.yaml"
                              if missing else "model has no provider set"}
        # openai-compat providers may have several endpoints configured; make
        # sure we test the one we would actually use for a request.
        if callable(getattr(provider, "pick_endpoint", None)):
            provider.pick_endpoint(cache_ok=False)
        # R223 fix: Ollama has its own reachability/context probe (see
        # OpenAICompatProvider._is_ollama/_probe/live_context_limit) and
        # never needs the "local" sentinel below — its provider config's
        # `type: ollama` already says unambiguously "this is a real local
        # backend", the same way llama.cpp's /props does. Before this fix
        # any Ollama model fell straight into the "remote API" branch next
        # (api_key-gated), and Ollama needs no key — every Ollama model
        # showed a false "✘ remote API" at startup regardless of whether it
        # was actually reachable.
        is_ollama = callable(getattr(provider, "_is_ollama", None)) \
            and provider._is_ollama()
        if is_ollama:
            try:
                if not provider._probe(provider.base_url):
                    return {"ok": False, "detail": "unreachable", "kind": "refused",
                            "url": provider.base_url}
                model = self.current.get("model", "?")
                n_ctx = provider.live_context_limit(model)
                detail = f"{model} ready, ctx {n_ctx}" if n_ctx \
                    else f"{model} ready, ctx unknown"
                return {"ok": True, "detail": detail}
            except Exception as e:
                return _health_fail(e, provider.base_url)
        # /props is llama.cpp-only and reports whatever's actually loaded on
        # the LOCAL backend — meaningless for a real remote model. A gateway
        # that unifies local + remote behind one LAN base_url (aurora-
        # gateway) means the base_url alone can't tell them apart anymore;
        # only the "local" sentinel (config's `model: local` entry) can, so
        # any other selected model must skip the /props probe entirely
        # instead of silently reporting the wrong (locally-loaded) model.
        if self.current.get("model") != "local":
            if provider.api_key:
                return {"ok": True, "detail": "remote API"}
            return {"ok": False, "detail": "no API key set", "kind": "nokey"}
        try:
            from .providers.openai_compat import _is_bare_ip
            base = provider.base_url.removesuffix("/v1")
            # R245: same rule as the provider's own probe — ask the provider
            # for its headers instead of rebuilding them here, so the
            # `api_key: none` convention can't mean two different things
            # depending on which code path reached the server.
            headers = provider._auth_headers() \
                if callable(getattr(provider, "_auth_headers", None)) \
                else ({"Authorization": f"Bearer {provider.api_key}"}
                      if provider.api_key else {})
            # R326: the provider's pooled client (keep-alive + the IPv4/IPv6
            # race), not a bare httpx.get with a fresh TLS handshake per probe
            # R724: which is not httpx for a plain local server
            if callable(getattr(provider, "_probe_client", None)):
                r = provider._probe_client(provider.base_url).get(
                    f"{base}/props", headers=headers, timeout=5)
            else:
                import httpx
                r = httpx.get(f"{base}/props", headers=headers, timeout=5,
                              verify=not _is_bare_ip(provider.base_url))
            r.raise_for_status()
            props = r.json()
            # R295: an idle-unloaded server (an idle manager or gateway)
            # answers `{"sleeping": true, "model_path": null}`. That is a
            # healthy backend that loads on the first request — it used to
            # render as "? ready, ctx unknown — /props schema changed?
            # (llama.cpp upgrade)" at every startup, a false alarm.
            if props.get("sleeping"):
                return {"ok": True,
                        "detail": "asleep — the model loads on the first "
                                  "request (expect a slower first reply)"}
            n_ctx = props.get("default_generation_settings", {}).get("n_ctx")
            model = (props.get("model_path") or "?").rsplit("/", 1)[-1]
            # degrade LOUDLY: a llama.cpp upgrade that moves n_ctx/model_path
            # in /props must read as "schema changed", never as a blank field
            # (see documents/CHANGELOG_TECHNICAL.md "Upgrade surfaces")
            if n_ctx is None or model == "?":
                return {"ok": True,
                        "detail": (f"{model} ready, ctx unknown — /props "
                                   "schema changed? (llama.cpp upgrade)")}
            return {"ok": True, "detail": f"{model} ready, ctx {n_ctx}"}
        except Exception as e:
            return _health_fail(e, provider.base_url)

    def diagnosis_for(self, health: dict) -> "diagnose.Diagnosis | None":
        """R345: cause + fixes for a failed health result of the CURRENT model."""
        if health.get("ok"):
            return None
        cur = self.current
        pname = cur.get("provider") or ""
        pcfg = (self.cfg.get("providers") or {}).get(pname, {}) or {}
        url = health.get("url") or ""
        bases = pcfg.get("base_url")
        if not url and bases:
            url = bases[0] if isinstance(bases, list) else bases
        return diagnose.diagnose(
            health.get("kind") or diagnose.classify(health.get("detail", "")),
            provider=pname, url=url, model=cur.get("model", ""),
            key_env=pcfg.get("api_key_env", "") or "",
            detail=health.get("detail", ""),
            is_ollama=pcfg.get("type") == "ollama",
            local=cur.get("model") == "local" or pcfg.get("type") == "ollama",
            installed=diagnose.server_installed(pcfg.get("type") == "ollama", url),     # R579
            alternatives=self.answering_models(exclude=cur))

    def answering_models(self, exclude: dict | None = None, timeout: float = 1.0) -> list[str]:
        """R579: configured models (as `provider · model`) whose server takes a TCP connection now, local ones
        first; a hosted one counts only when its key is stored. One connect per distinct host, all at once, at
        most `timeout` seconds in total; never raises. A TCP connect only: an HTTP request would wake a model the
        idle manager put to sleep."""
        import socket
        import threading
        from urllib.parse import urlparse
        from .providers.openai_compat import _is_lan_host
        rows = []
        for m in self.models:
            if exclude and m.get("provider") == exclude.get("provider") and m.get("model") == exclude.get("model"):
                continue
            pcfg = (self.cfg.get("providers") or {}).get(m.get("provider"), {}) or {}
            bases = pcfg.get("base_url")
            bases = bases if isinstance(bases, list) else [bases] if bases else []
            if not bases or not self._has_key(m.get("provider")):
                continue
            rows.append((m, [str(b) for b in bases]))
        hosts = {}
        for _m, bases in rows:
            for b in bases:
                u = urlparse(b)
                if u.hostname:
                    hosts[(u.hostname, u.port or (443 if u.scheme == "https" else 80))] = None
        up: dict = {}

        def probe(hp):
            try:
                with socket.create_connection(hp, timeout=timeout):
                    up[hp] = True
            except Exception:
                up[hp] = False
        threads = [threading.Thread(target=probe, args=(hp,), daemon=True) for hp in list(hosts)[:16]]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout)
        out = []
        for m, bases in rows:
            hit = False
            for b in bases:
                u = urlparse(b)
                if u.hostname and up.get((u.hostname, u.port or (443 if u.scheme == "https" else 80))):
                    hit = True
            if hit:
                out.append((0 if any(_is_lan_host(b) for b in bases) else 1, f"{m.get('provider')} · {m.get('model')}"))
        return [name for _k, name in sorted(out, key=lambda r: r[0])]

    def set_redact_secrets(self, on: bool) -> None:
        self.redact_secrets = on
        persist_runtime_value(self.cfg, "redact_secrets", on)

    def _secret_challenge(self, fe: Frontend, context: str, matches: list,
                          source_text: str = "") -> str:
        """Wraps fe.secret_challenge to handle 'always': allowlist every
        matched value in this challenge, persist it, then treat the turn as
        'keep' — the caller (send()/agent loop) never sees a 4th outcome."""
        decision = fe.secret_challenge(context, matches, source_text=source_text)
        if decision == "always":
            self.add_secret_allowlist_entries(m.text for m in matches)
            fe.notify(f"allowlisted {len(matches)} value(s) — "
                     f"won't be flagged again")
            return "keep"
        if decision == "keep" and context.startswith("tool:"):
            # R329: "keep" on a tool's output is remembered for the session,
            # so reading the same file again does not re-ask. Never persisted,
            # and not applied to prompts/replies/writes.
            hashes = {secretscan.hash_value(m.text) for m in matches}
            self.secret_session_keep |= hashes
        return decision

    def add_secret_allowlist_entries(self, values) -> None:
        """Persist confirmed false positives as hashes (never raw values)."""
        self.secret_allowlist.update(secretscan.hash_value(v) for v in values)
        persist_runtime_value(self.cfg, "secret_allowlist",
                              sorted(self.secret_allowlist))

    def clear_secret_allowlist(self) -> None:
        self.secret_allowlist = set()
        persist_runtime_value(self.cfg, "secret_allowlist", [])

    def set_multiline(self, on: bool) -> None:
        self.multiline = on
        persist_runtime_value(self.cfg, "multiline", on)

    # ── resume ────────────────────────────────────────────────────────────
    def resume_from(self, session_id: str) -> int:
        """Rebuild plain-text history from a past session's JSONL (R20).
        Rebuilt as flat text (tool blocks aren't replayed), shaped for the
        current provider. Returns the number of turns restored."""
        past = Session(session_id)
        restored = 0
        had_any = False
        msgs: list[dict] = []
        marks: list[tuple] = []        # R665: how things stood before each prompt, for a retry to go back to
        for r in past.iter_records():
            ev, text = r.get("event"), r.get("text", "")
            if ev == "clear" and r.get("forget"):      # R658: what /clear dropped stays dropped
                msgs, restored, had_any, marks = [], 0, had_any or restored > 0, []
                continue
            if ev == "web_retry" and marks:   # R665: the retried prompt and what followed it are gone
                had_any = had_any or restored > 0
                n, last = marks.pop()
                del msgs[n:]
                if msgs:
                    msgs[-1]["content"] = last
                restored = sum(1 for m in msgs if m["role"] == "user")
                continue
            if ev not in ("user", "assistant") or not text:
                continue
            role = ev if ev == "user" else "assistant"
            # R128: never restore two consecutive messages of the same role.
            # `send()` logs its `user` event unconditionally, but R95e
            # deliberately skips the `assistant` log when a turn produced
            # nothing (provider error, interrupt, cancel) — so a failed turn
            # followed by a retry leaves two adjacent `user` records in the
            # log, and replaying them verbatim rebuilds exactly the invalid
            # sequence R44/R95e/R125 each prevent on the LIVE path. Providers
            # that enforce strict role alternation (Anthropic-family models
            # via OpenRouter) reject it on the first send after --continue.
            # Merge rather than drop: the earlier prompt is real context the
            # user typed, and losing it silently would be its own surprise.
            if role == "user":
                marks.append((len(msgs), msgs[-1]["content"] if msgs else None))
            if msgs and msgs[-1]["role"] == role:
                msgs[-1]["content"] += "\n\n" + text
                continue
            msgs.append({"role": role, "content": text})
            # R171: count TURNS (one per user message), not messages — the
            # caller (`__main__`'s "(N turns)" print) means a user/assistant
            # exchange, and counting both roles doubled it.
            if role == "user":
                restored += 1
        # R170c: a session that crashed mid-turn (provider error, kill -9,
        # power loss) logs its `user` record and never reaches the
        # `assistant` reply, so the log's last record is a dangling `user`.
        # R128 above only merges CONSECUTIVE same-role records within this
        # replay — it has nothing to merge here, since there's no second
        # `user` record yet. Left alone, `send()` appends its own new `user`
        # message unconditionally, producing two adjacent `user` turns that
        # strict-alternation providers (Anthropic-family, via OpenRouter)
        # reject on the very first request after `--continue`. Drop it
        # before restoring — the prompt is still in the log for `/context`
        # or a human reading the JSONL, just not replayed into live history
        # where it would never get an answer anyway.
        had_any = had_any or restored > 0
        if msgs and msgs[-1]["role"] == "user":
            msgs.pop()
            restored -= 1
        if had_any:
            # still resume the SESSION (keep appending to the same log) even
            # if the only record was the dangling prompt just dropped above
            # — restarting into a brand-new session id would silently fork
            # the log the user thinks they're continuing.
            self.messages = msgs
            self.session = past
            # the gauge would otherwise read 0 on a resumed session until the
            # first new turn, while a full history is already loaded (R90g).
            # Estimated, not exact: the real count only comes back with the
            # next provider response.
            # R96k: sum the lengths instead of materializing the whole
            # history as one joined string just to take len(...) // 4 — same
            # answer (a plain "".join adds no separator chars), without the
            # transient full-history copy on a long resumed session.
            total_chars = sum(len(str(m.get("content", ""))) for m in msgs)
            self._used = total_chars // 4
            # R159: a resumed session keeps appending to the SAME log, so its
            # earlier folds are part of this session's count — a `--continue`
            # that reported 0 after ten folds would make the counter mean
            # "since this process started", which is not what the bar claims.
            # Counted from the log rather than carried in state because the
            # log is the only thing that survives the restart.
            self.compactions = sum(1 for r in past.iter_records()
                                   if r.get("event") == "compact")
            # R171: seed the live $ gauge from the resumed session's own
            # logged usage — otherwise `self._cost` (constructor default 0.0)
            # only counts spend from turns run AFTER --continue, while
            # `/context <id>` (which reads the same log fresh each time)
            # shows the session's true total. Same pricing basis as
            # `/context`'s per-model breakdown, so the two never disagree.
            from .ctxtree import model_breakdown_lines
            from .providers.openai_compat import price_for
            from .session import usage_by_model
            usage = usage_by_model(session_id)
            _, self._cost = model_breakdown_lines(usage)
            self._cost_priced = any(price_for(m) for m in usage)
        return restored


def _close_provider(provider) -> None:
    """Release a discarded provider's pooled HTTP connections (R145b). Must
    never raise: this runs on the `/model` switch path, and failing to tidy
    up an old provider is not a reason to fail building the new one."""
    for client in getattr(provider, "_http", {}).values():
        try:
            client.close()
        except Exception:
            pass


def _clip_args(args: dict) -> dict:
    """Tool arguments for the session log: string values capped at 4000
    chars, like the output beside them (a write_file body is already on disk)."""
    return {k: (v[:4000] if isinstance(v, str) else v) for k, v in (args or {}).items()}


def _assistant_text(msg: dict) -> str:
    c = msg.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(b.get("text", "") for b in c if b.get("type") == "text")
    return ""
