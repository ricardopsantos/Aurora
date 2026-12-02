"""Secret detection + redaction (R58). Pure text in, matches/text out — no
UI, no I/O, so it's trivially unit-testable and usable from both the engine
(user prompts) and the agent loop (tool output) without either owning policy.

The scanner is the core's (crates/aurora-core/src/secrets.rs, R707)."""

import hashlib
from dataclasses import dataclass

@dataclass(frozen=True)
class Match:
    kind: str
    start: int
    end: int
    text: str


def hash_value(value: str) -> str:
    """SHA-256 of a matched value — what the allowlist stores, never the raw
    value itself. A false positive gets saved to disk/config as this hash,
    not as plaintext, even though the value usually isn't a real secret."""
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()


def scan(text: str, allowlist: set[str] | None = None) -> list[Match]:
    """R707: every secret the core finds, in document order, never overlapping. `allowlist` holds `hash_value()`
    hashes to leave out. turncore.CoreUnavailable when nothing could scan: the caller must not send the text."""
    if not text:
        return []
    from . import turncore
    found = [Match(kind, s, e, text[s:e]) for kind, s, e in turncore.active().scan_secrets(text)]
    return [m for m in found if hash_value(m.text) not in allowlist] if allowlist else found


def redact(text: str, matches: list[Match]) -> str:
    """Replace every matched span with <secret>.

    R96d: was right-to-left `text = text[:m.start] + "<secret>" + text[m.end:]`
    per match — every substitution rebuilds and copies the ENTIRE string, so
    redacting a match-dense blob (a big .env, a token-heavy log — exactly the
    R58 case) was O(matches × len(text)). A single left-to-right pass that
    accumulates the untouched-between-matches slices and `"".join()`s once at
    the end has the same "earlier spans stay valid" property (each slice is
    read before any substitution happens) and is linear.

    R221: `matches` from `scan()` never overlap (its own claim-bitmap
    guarantees that), but this is a PUBLIC function a caller can feed
    anything — a match fully or partially nested inside an earlier one used
    to make `pos` jump BACKWARD to the inner match's end, and the next slice
    (`text[pos:start]`) then re-emitted the tail of the outer secret verbatim
    around the inner `<secret>` marker: exactly the leak this function
    exists to prevent. A match already entirely covered by `pos` is skipped;
    a partially-overlapping one is clamped to start no earlier than `pos`."""
    if not matches:
        return text
    out: list[str] = []
    pos = 0
    for m in sorted(matches, key=lambda mm: mm.start):
        if m.end <= pos:
            continue   # fully covered by an earlier, larger match already redacted
        start = max(m.start, pos)
        out.append(text[pos:start])
        out.append("<secret>")
        pos = m.end
    out.append(text[pos:])
    return "".join(out)


def preview(matches: list[Match], max_items: int = 5) -> str:
    """A short, human-readable summary for the challenge prompt — kinds
    found, not the raw secret text (the whole point is not to echo it back)."""
    kinds = [m.kind for m in matches]
    counts: dict[str, int] = {}
    for k in kinds:
        counts[k] = counts.get(k, 0) + 1
    parts = [f"{v}× {k}" if v > 1 else k for k, v in counts.items()]
    shown = parts[:max_items]
    more = len(parts) - len(shown)
    return ", ".join(shown) + (f" (+{more} more kind{'s' if more != 1 else ''})"
                               if more > 0 else "")


def _line_span(text: str, start: int, end: int, context: int = 40):
    """Return the (start, end) indices of the surrounding line fragment,
    limited to `context` chars on each side of the matched span."""
    ls = text.rfind("\n", 0, start) + 1
    le = text.find("\n", end)
    if le == -1:
        le = len(text)
    ls = max(ls, start - context)
    le = min(le, end + context)
    return ls, le


def format_matches(text: str, matches: list[Match],
                   context: int = 40, max_items: int = 10,
                   mask: bool = False) -> list[str]:
    """Return human-readable lines for a secret challenge: one line per
    match showing the surrounding context with the matched token in bold
    (using ANSI escape codes so it stands out in both the classic REPL and
    the TUI's chat pane).

    `mask` (feature request, 2026-07-27): the secret challenge is the ONE
    place in Aurora that prints a detected secret in full, unconditionally
    — worse than the transcript itself, which at least redacts on the
    user's own "redact" choice. `mask=True` shows the surrounding context
    and which KIND matched (still the useful part for deciding
    keep/redact/stop) but never the token itself, so the challenge is safe
    to run on a shared screen. A toggle, not the default, so the existing
    "show me exactly what matched" behavior is unchanged unless asked for."""
    BOLD = "\x1b[1m"
    RESET = "\x1b[0m"
    lines: list[str] = []
    for i, m in enumerate(matches[:max_items], 1):
        ls, le = _line_span(text, m.start, m.end, context)
        before = text[ls:m.start]
        token = text[m.start:m.end]
        after = text[m.end:le]
        shown = f"<{m.kind} hidden>" if mask else token
        lines.append(f"  {i}. {m.kind}: {before}{BOLD}{shown}{RESET}{after}")
    if len(matches) > max_items:
        lines.append(f"  … and {len(matches) - max_items} more")
    return lines
