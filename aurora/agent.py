"""What the front ends and the core adapter share about a turn: its callbacks, its outcome and the wording of a
failed request. The loop itself is behind `turncore.py`.
"""

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field

from .providers.base import (
    side_completion,
)


def _provider_label(provider) -> str:
    """A generic, non-identifying descriptor for user-facing connectivity
    messages — NEVER the raw config-key name (`provider.name`, e.g. a
    VPN/LAN entry a user may have keyed with something personal) and
    NEVER a local base_url (a MagicDNS/LAN hostname can bake in a personal
    name too). Config is user data; Aurora never echoes it back verbatim."""
    base = getattr(provider, "base_url", "")
    if not base:
        return "the API"
    try:
        from .providers.openai_compat import _is_lan_host
        if _is_lan_host(base):
            return "local backend"
    except Exception:
        pass
    from urllib.parse import urlparse
    return urlparse(base).hostname or "remote backend"   # public SaaS domains are fine to show


def _is_ollama(provider) -> bool:
    """R455 (#25): an Ollama provider gets Ollama advice, not llama.cpp's."""
    try:
        return bool(provider._is_ollama())
    except Exception:
        return False


def _connectivity_hint(provider) -> str:
    """A command the user can run to test the same connection themselves —
    concrete for a public remote host (its domain isn't personal), generic
    (no hostname) for a local/LAN one."""
    base = getattr(provider, "base_url", "")
    if not base:
        return ""
    try:
        from .providers.openai_compat import _is_lan_host
        if _is_lan_host(base):
            return ("test it yourself: curl -m 5 <your provider's base_url "
                    "from config.yaml>/health")
    except Exception:
        pass
    return (f"test it yourself: curl -m 5 -o /dev/null -s -w '%{{http_code}}\\n' "
            f"{base}")


_EXPLAIN_PROMPT = """\
Explain in 2-4 plain-English sentences what this tool call will do and \
why it might be run, for a user who is deciding whether to approve it. \
Be concrete about side effects — what gets written, changed, or executed \
— rather than restating the raw arguments verbatim.

Tool: {name}
Arguments: {args}
"""


def _explain_tool_call(provider, model, name: str, args: dict,
                       cancel=None, spend=None) -> str:
    """R103: the approval gate's "explain" option. A one-off, tool-free
    model completion describing what a PENDING call will do — never added
    to the conversation history, same "side completion" shape as
    memory._draft()/gitcommit.draft_message(). Deliberately asked of the
    SAME provider/model already selected for the turn: an explanation from
    a different model than the one that chose to make the call would be
    answering for a decision it didn't make."""
    ask = _EXPLAIN_PROMPT.format(name=name, args=json.dumps(args, indent=2))
    try:
        # R255: `side_completion`, not a bare `provider.turn` — see there for
        # why reading `result.text` alone silently discarded the explanation
        # on a thinking model, which is what made this option look broken.
        # R257: the ONE caller that opts into the reasoning fallback —
        # here the reasoning is prose the user reads, not an artifact
        # some later step consumes. See `side_completion`.
        out = side_completion(provider, model, ask, cancel=cancel,
                              reasoning_fallback=True, spend=spend)
        return out or ("(no explanation returned — skip with 'n' and ask "
                       "in chat instead)")
    except Exception as e:
        return f"[explain failed: {e.__class__.__name__}: {e}]"


# R314: with auto-approve on, the iteration-cap prompt is skipped only until
# a turn hits either backstop — a looping model must not run unattended forever.
AUTO_CONTINUE_MAX_ROUNDS = 50
AUTO_CONTINUE_MAX_SECS = 3600
# R350: rounds in a row where EVERY call repeated last round's call and result.
# The in-band nudge is advisory and a weak model ignores it (80 re-reads of one
# file, 2026-10-24), so past this the turn ends instead of burning tokens.
REPEAT_ROUNDS_STOP = 3


@dataclass
class AgentCallbacks:
    on_text: Callable[[str], None]                 # streamed assistant text
    on_tool_start: Callable[[str, dict], None]     # tool name, args (pre-run)
    on_tool_result: Callable[[str, str], None]     # tool name, output
    approve: Callable[[str, dict, str], object]    # -> 'y'|'n'|'a'|'s'|'c' or (key, note)
    ask_continue: Callable[[int], object]          # -> bool or (bool, guidance)
    notify: Callable[[str], None]                  # notices (degrade, cancel)
    cancelled: Callable[[], bool]                  # poll for a user cancel (Esc/Ctrl+C)
    checkpoint: Callable[[str, dict], object] | None = None  # pre-mutation snapshot (R47/R181)
    # arguments of the call whose result `on_tool_result` is being told about,
    # so the session log can record WHAT ran, not just what it printed; {} for
    # results that never ran a call (skips, denials)
    call_args: dict = field(default_factory=dict)
    on_request: Callable[[], None] | None = None   # an LLM request is starting
    # R262: `/auto-approve on` — polled fresh per gated call (not read once
    # at turn start) so toggling it mid-turn takes effect on the very next
    # tool call, same as every other live `/command` this loop already
    # reads through a callback instead of a snapshot. None means "no such
    # concept" for a caller that never wires it — treated as always-off.
    auto_approve: Callable[[], bool] | None = None
    # R314: True while the iteration-cap prompt should be skipped (TUI with
    # /auto-approve on). Separate from auto_approve so headless --yes keeps
    # honouring an explicit --max-steps.
    auto_continue: Callable[[], bool] | None = None
    # R58: secret-redaction challenge. None means the feature is OFF (the
    # engine only ever sets this when runtime.redact_secrets is true) — the
    # agent loop then skips scanning entirely, no cost when disabled.
    # (context_label, matches) -> 'keep' | 'stop' | 'redact'
    secret_challenge: Callable[[str, list], object] | None = None
    # R58: hashes (secrets.hash_value) of confirmed false positives — matches
    # against these are dropped before secret_challenge ever fires again
    secret_allowlist: set | None = None
    # R329: hashes the user chose to "keep" this session; consulted only for
    # tool OUTPUT scans, never for prompts, replies or writes
    secret_session_keep: set | None = None
    # R339: `/plan on` — every call that would need approval is refused with a
    # "describe it in your plan" result instead of being asked or run.
    plan_mode: Callable[[], bool] | None = None
    # R340: () -> (state, message); state "ok" | "warn" | "stop". Polled once
    # per round, after the model answered and before its tool calls run.
    budget: Callable[[], tuple[str, str]] | None = None
    # R712: the same counts of a request outside the rounds (a compaction's summary, "explain")
    spend: Callable[[int, int, int], None] | None = None
    # R192: (input_tokens, output_tokens, cached_input_tokens) per round.
    on_usage: Callable[[int, int, int], None] | None = None
    # R133c: every outcome of the approval gate, including the ones that never
    # ask the user (allowlisted, denied by policy). Wired at the gate itself
    # rather than around `approve` because a daily driver with an allowlist
    # takes the no-question path most of the time — logging only the asked
    # ones would under-report exactly the common case.
    # (tool, decision, detail) — decision is one of _APPROVAL_DECISIONS.
    on_approval: Callable[[str, str, str], None] | None = None
    # R348: lines the user typed while this turn was running. Drained when the
    # round's last tool result is written, so the model reads them before its
    # next step, exactly like a "Comment" at the approval gate. None = no such
    # channel (headless).
    steer: Callable[[], list[str]] | None = None
    # R348: the approval menu's "Yes, and turn auto-approve ON" answer.
    set_auto_approve: Callable[[bool], None] | None = None


# R133c: the closed set of gate outcomes. Kept as data so the session log and
# any reader agree on the vocabulary instead of matching free text.
_APPROVAL_DECISIONS = ("allowlisted", "approved", "always_allow", "denied",
                       "denied_policy", "always_deny", "steered", "stopped",
                       "auto_approved", "plan_mode", "session_allow")


def _diagnosable(msg: str) -> bool:
    from . import diagnose
    return diagnose.classify(msg) in ("auth", "notfound", "tls", "dns")


@dataclass
class Turn:
    """Outcome of one user turn, for logging + token accounting."""
    input_tokens: int = 0     # last request's prompt size (context gauge)
    billed_input: int = 0     # SUM of prompt tokens across iterations (cost)
    output_tokens: int = 0    # SUM of completions across iterations (cost)
    # last request's completion size. What actually still occupies the
    # context window is the LAST prompt plus the LAST reply — every earlier
    # round's output is already counted inside the next round's prompt, so
    # summing them into the gauge double-counts and overstates usage on any
    # multi-tool turn (R90d). Cost keeps using the sums above.
    last_output_tokens: int = 0
    # R91: SUM of prompt tokens the provider served from its cache across the
    # turn's iterations — the visible payoff of the cache breakpoint, shown by
    # /cost. Not subtracted from billed_input: providers price a cache read
    # cheaper but not free, and the discount isn't reported uniformly, so the
    # cost estimate stays a deliberate UPPER bound.
    cached_input: int = 0
    # R133a: SUM of reasoning tokens across iterations — a SUBSET of
    # output_tokens, never added to it. `reasoning_chars` is the streamed
    # fallback for backends that report no reasoning_tokens (local llama.cpp).
    reasoning_tokens: int = 0
    reasoning_chars: int = 0
    # /model picker (feature request, 2026-07-27): wall time of the LAST
    # successful `provider.turn()` call this turn made — a cached, no-probe
    # signal of "how fast is this model responding right now", logged
    # alongside the assistant record so the picker can read it back later
    # without a live network call. Overwritten each round; the final value
    # is whichever round completed last, which is what a "how did this model
    # just do" reading should mean, not the sum/average across a multi-tool
    # turn.
    last_request_latency: float = 0.0
    # R352: output tokens and seconds spent GENERATING (first streamed token
    # to the end of the request, so prompt processing is not counted) — the
    # status bar's average tokens/second.
    gen_tokens: int = 0
    gen_secs: float = 0.0
    iterations: int = 0
    # R266: did this turn append ANY assistant message? The engine used to
    # infer it from `len(messages)` growing, which a mid-turn fold (R154)
    # shrinks in place — a productive turn then read as "produced nothing".
    produced: bool = False
    degraded: bool = False
    cancelled: bool = False
    events: list = field(default_factory=list)


def provider_error_notices(provider, msg: str) -> list[str]:
    """The notices a failed provider request gets, on either core (R504): classified, never the raw exception where
    it could name a private config key."""
    out: list[str] = []
    if "exceed" in msg and "context" in msg:
        out.append(f"provider error: {msg}")
        out.append("context is full — /compact to summarize and continue, "
                  "or /clear to start fresh")
    elif re.search(r"(?<!\d)429(?!\d)", msg) or ("rate" in msg.lower() and "limit" in msg.lower()):   # R564: whole number
        # a free-tier model (e.g. an OpenRouter ":free" variant) shares
        # a rate-limited pool across everyone using it without their
        # own key on that specific upstream — not a bug, an expected
        # limit. The raw error is a wall of provider JSON; give the
        # actionable summary instead.
        out.append("rate-limited by the provider — this model's free "
                  "tier is shared; try again shortly, add your own "
                  "provider key to get your own limit, or /model to "
                  "switch to another backend")
    elif any(s in msg.lower() for s in
             ("timed out", "connect", "unreachable", "refused")):
        # NEVER echo the raw exception here: it embeds the provider's
        # config-key name (e.g. `{self.name} request failed: ...` —
        # a user may key their private server with something personal).
        # Classify local vs remote instead — the connectivity problem
        # can be on ANY provider, so don't assume it was the local one.
        label = _provider_label(provider)
        hint = _connectivity_hint(provider)
        # R345: the same cause/fix list the startup panel shows — no
        # host, URL or config-key name (see the NEVER above)
        from . import diagnose as _dg
        d = _dg.diagnose(_dg.classify(msg), local=label.startswith("local"),
                         is_ollama=_is_ollama(provider),   # R455 (#25)
                         installed=_dg.server_installed(_is_ollama(provider), getattr(provider, "base_url", "")))   # R579
        out.append(f"{label} unreachable — check your connection, or "
                  "/model to switch to another backend"
                  + (f"\n  {hint}" if hint else "")
                  + "\n" + "\n".join(_dg.render(d, indent="  ")))
    elif _diagnosable(msg):
        # R345: a rejected key / unknown model / bad certificate is not
        # "provider error: <wall of JSON>" — say what to do about it
        from . import diagnose as _dg
        d = _dg.diagnose(_dg.classify(msg), local=False)
        out.append(f"{_provider_label(provider)} failed — {d.cause}\n"
                  + "\n".join(_dg.render(d, indent="  ")[1:]))
    else:
        out.append(f"provider error: {msg}")
    return out


