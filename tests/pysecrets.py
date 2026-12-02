"""Secret detection + redaction (R58). Pure text in, matches/text out — no
UI, no I/O, so it's trivially unit-testable and usable from both the engine
(user prompts) and the agent loop (tool output) without either owning policy.

Two passes: known key/token SHAPES (regex, deterministic — includes GUIDs/
UUIDs, sometimes used as API keys/session tokens, not just harmless
correlation IDs), plus an ENTROPY fallback for ad-hoc tokens that don't match
any known shape (a random 33-char string handed out by some internal tool has
no "shape" to match, but is still clearly not English text or a hex hash/git
SHA). The entropy pass runs only on spans the shape pass didn't already
claim, and explicitly excludes pure-hex strings (git SHAs, MD5/SHA digests)
as its own false-positive guard — narrower than "exclude anything hash- or
UUID-shaped": UUIDs are caught deliberately by the shape pass above."""

import hashlib
import math
import re
from collections import Counter
from dataclasses import dataclass

# (name, compiled pattern). Every pattern's TOTAL match is what gets redacted —
# for the .env-style rule that means "KEY=value", not just the value, since
# hiding only the value while leaving `AWS_SECRET_ACCESS_KEY=` visible still
# tells a reader which secret it was (fine) but the assignment shape is kept
# for readability: see `redact()`.
PATTERNS: list[tuple[str, re.Pattern]] = [
    # GUIDs/UUIDs are sometimes used as API keys/session tokens (not just
    # harmless request/correlation IDs) — flagged as a real match, not left to
    # the entropy fallback (which explicitly excludes them as a hash/UUID
    # false-positive guard; this is the deliberate, narrower exception to that)
    ("GUID/UUID", re.compile(r"(?a:\b)[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}"
                             r"-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}(?a:\b)")),
    ("AWS access key",     re.compile(r"(?a:\b)(?:AKIA|ASIA)[0-9A-Z]{16}(?a:\b)")),
    ("GitHub token",       re.compile(r"(?a:\b)gh[pousr]_[A-Za-z0-9]{36,}(?a:\b)")),
    ("Slack token",        re.compile(r"(?a:\b)xox[baprs]-[A-Za-z0-9-]{10,}(?a:\b)")),
    ("Stripe key",         re.compile(r"(?a:\b)(?:sk|pk)_live_[A-Za-z0-9]{16,}(?a:\b)")),
    # R598: named shapes for keys the entropy fallback only caught by luck and
    # labelled "High-entropy token" (a JWT came out as three of them)
    ("Anthropic key",      re.compile(r"(?a:\b)sk-ant-[A-Za-z0-9_-]{20,}")),
    ("GitHub fine-grained token", re.compile(r"(?a:\b)github_pat_[A-Za-z0-9_]{22,}")),
    ("Google API key",     re.compile(r"(?a:\b)AIza[0-9A-Za-z_-]{35}")),
    ("JWT",                re.compile(r"(?a:\b)eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}")),
    ("OpenAI-style key",   re.compile(r"(?a:\b)sk-[A-Za-z0-9]{20,}(?a:\b)")),
    # R278: Aurora's own remote provider. `sk-or-v1-<64 hex>` fails the
    # OpenAI shape above (a hyphen after `sk-or`) and the entropy fallback
    # (lower-case hex has no upper-case letter) — so it went undetected.
    ("OpenRouter key",     re.compile(r"(?a:\b)sk-or-v1-[0-9a-fA-F]{32,}(?a:\b)")),
    ("Bearer token",       re.compile(r"(?a:\b)Bearer\s+[A-Za-z0-9\-._~+/]{16,}=*")),
    ("Private key block",
     re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----(?:[\s\S]+?"
                r"-----END [A-Z ]*PRIVATE KEY-----|(?:\s*[A-Za-z0-9+/=]{40,})+)")),
    # R588: the password of a `scheme://user:password@host` URL (database
    # URLs, git remotes, proxy settings). A short password has no shape and
    # too little entropy for the fallback, so it went through in clear; only
    # `user:password` is redacted, the scheme and host stay readable.
    ("URL credential",     re.compile(r"(?<=://)(?:[^\s:/@]|[\x1c-\x1f])+:(?:[^\s/@]|[\x1c-\x1f])+(?=@)")),
    # .env-style assignment: KEY=value where KEY names a credential.
    # R95d: the name prefix is OPTIONAL. It used to be mandatory
    # (`[A-Za-z_][A-Za-z0-9_]*`), which quietly excluded the most canonical
    # spellings of all — a bare `API_KEY=`, `SECRET=`, `TOKEN=` or
    # `PASSWORD=` at the start of a line matched nothing, so the commonest
    # shape in a .env file or an `env` dump sailed through R58 untouched.
    # `PWD` is the exception that KEEPS a mandatory prefix: bare `PWD=` is
    # the shell's own working-directory variable, present in every `env`
    # dump and never a credential, while `DB_PWD=` is. The other names are
    # credentials on their own.
    ("Env credential",
     # R278: an optional `export ` — the shape of every .bashrc/.zshrc/
     # .envrc credential line, which the line-start anchor used to miss.
     re.compile(r"(?im)^[ \t]*(?:export[ \t]+)?(?:"
                r"[A-Za-z0-9_]*(?:API[_-]?KEY|SECRET|TOKEN|PASSWORD|PASSWD)"
                r"[A-Za-z0-9_]*"
                r"|[A-Za-z0-9_]+PWD[A-Za-z0-9_]*"
                # R450 (B5): names that END in PASS (MYAPP_DBPASS=), as the command env filter already treats _PASS
                r"|(?-i:[A-Z0-9_]+PASS|[a-z0-9_]+_pass)(?=[ \t]*=)"
                r")[ \t]*=[ \t]*[\S\x1c-\x1f]+")),
]

# R96g: a cheap literal prerequisite per pattern — if NONE of a pattern's
# literals appear anywhere in the text, the regex cannot possibly match, so
# skip `finditer` entirely. `in` on a plain str is a C-level substring search
# (effectively memchr), far cheaper than running even a fast regex engine
# over the same text. Every pattern here does need SOME literal substring —
# `GUID/UUID` and `Env credential` don't (their "prefix" is a dash pattern /
# any of five different variable-name shapes), so those two are exempt
# (`None`) and always scanned. A guard tuple only needs to be a SUPERSET of
# what the regex requires — "gh" instead of the five real prefixes below
# would still be correct, just filter less; the tighter list only wins more.
_LITERAL_GUARD: dict[str, tuple[str, ...] | None] = {
    "GUID/UUID": None,
    "AWS access key": ("AKIA", "ASIA"),
    "GitHub token": ("ghp_", "gho_", "ghu_", "ghs_", "ghr_"),
    "Slack token": ("xoxb-", "xoxa-", "xoxp-", "xoxr-", "xoxs-"),
    "Stripe key": ("_live_",),          # covers both sk_live_ and pk_live_
    "Anthropic key": ("sk-ant-",),
    "GitHub fine-grained token": ("github_pat_",),
    "Google API key": ("AIza",),
    "JWT": ("eyJ",),
    "OpenAI-style key": ("sk-",),
    "OpenRouter key": ("sk-or-v1-",),
    "Bearer token": ("Bearer",),
    "Private key block": ("-----BEGIN",),
    "URL credential": ("://",),
    "Env credential": None,
}


@dataclass(frozen=True)
class Match:
    kind: str
    start: int
    end: int
    text: str


_CODE_VALUE = re.compile(
    r"""^(?:["']{2}|[fFrRbB]["']|None$|True$|False$|null$|\w[\w.]*\()""")


def _is_code_value(line: str) -> bool:
    """R328: the value half of an `Env credential` hit is source code, not a
    secret — an empty string, an f-string, `None`, or a call such as
    `password=Condition(lambda: …)`. Real values are bare words or quoted
    text, so those still match."""
    _, _, val = line.partition("=")
    return bool(_CODE_VALUE.match(val.strip()))


_WORD_SEG = re.compile(r"^(?:[a-z]{1,12}|[A-Z][a-z]{0,11}|[A-Z]{1,5}|\d{1,3}[a-z]{0,2})$")


def _is_word_identifier(token: str) -> bool:
    """R328: `double-Esc-within-2s` — three or more short, ordinary word-shaped
    segments joined by `-`/`_` is a name, not random token material (random
    segments mix case inside one segment)."""
    segs = re.split(r"[-_]", token)
    return len(segs) >= 3 and all(_WORD_SEG.match(g) for g in segs)


def hash_value(value: str) -> str:
    """SHA-256 of a matched value — what the allowlist stores, never the raw
    value itself. A false positive gets saved to disk/config as this hash,
    not as plaintext, even though the value usually isn't a real secret."""
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()


# ── entropy fallback (catches ad-hoc tokens with no known vendor prefix) ───
# A contiguous run of "token" characters, 20+ long — long enough that English
# words/identifiers rarely reach it unbroken, short enough to still catch a
# plain API key/token handed out by some internal tool. The character set is
# deliberately narrow: excluding '/' breaks up file paths, and excluding '.'
# keeps file extensions from gluing onto otherwise benign names.
_CANDIDATE_RE = re.compile(r"(?a:\b)[A-Za-z0-9_\-+]{20,}(?a:\b)")
_HEX_RE = re.compile(r"^[0-9a-fA-F]+$")
# Timestamps / dated filenames like 20260710_211200_* or 2026-07-10_* look
# random but are not secrets. Anchor at the start of the token so a random
# key that merely contains a year in the middle is still allowed.
#
# R231: the field ranges are part of the check, not decoration. This was
# `^\d{4}[-_]?\d{2}[-_]?\d{2}`, which asks only "does this token START with
# eight digits" — so `99999999aB3xY7qLmZ2pQ8` (month 99, day 99) and any
# other numerically-prefixed token was written off as a timestamp and
# skipped by the entropy pass entirely. That is a silent false NEGATIVE in
# a detector, the one direction that matters: a missed secret is sent to the
# provider with no challenge, while a false positive only costs a prompt.
# Constraining month, day and century keeps every real dated filename
# matching while making the exemption mean what its name says.
_DATE_RE = re.compile(r"^(?:19|20)\d{2}[-_]?(?:0[1-9]|1[0-2])[-_]?"
                      r"(?:0[1-9]|[12]\d|3[01])(?:_\d{6})?")
# bits/char; random mixed-case+digit text sits ~4.5-5.5, English prose/plain
# hex/identifiers sit lower — tuned against the false positives below
_ENTROPY_THRESHOLD = 3.6


def _shannon_entropy(s: str) -> float:
    if not s:
        return 0.0
    n = len(s)
    counts = Counter(s)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def _is_hash_or_uuid(token: str) -> bool:
    """A git SHA or MD5/SHA hex digest — common, harmless, high-entropy-
    looking strings that are NOT secrets. (A UUID also matches this shape,
    but is moot here: the GUID/UUID pattern above claims it before the
    entropy pass ever runs, per the deliberate policy that UUIDs ARE flagged
    — this guard's real job is excluding pure-hex hashes/SHAs.)"""
    return bool(_HEX_RE.match(token.replace("-", "")))


def _is_date_or_timestamp(token: str) -> bool:
    """Dated filenames/timestamps like 20260710_211200_... — high-entropy
    looking but not secret."""
    return bool(_DATE_RE.match(token))


def scan(text: str, allowlist: set[str] | None = None) -> list[Match]:
    """Every match across all patterns plus the entropy fallback, in document
    order. Overlapping matches keep only the first claim on that span (regex
    patterns run first) — never redact the same span twice, which would
    misalign indices.

    `allowlist`, if given, is a set of `hash_value()` hashes — a match whose
    exact text hashes to an allowlisted entry is dropped before returning,
    so a confirmed false positive never re-triggers the challenge."""
    if not text:
        return []
    plain = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", lambda m: " " * len(m[0]), text)       # R711
    found: list[Match] = []
    # Claimed spans as a per-character bitmap, NOT a list of (start, end)
    # pairs: the list made every candidate re-scan every previous claim, so a
    # match-dense block (a fixtures file of UUIDs, a big .env, a token-heavy
    # log) cost O(matches²) on the worker thread, on by default. The mask is
    # O(span) to claim and O(span) to test — the whole scan is linear (R90e).
    claimed = bytearray(len(text))

    def _overlaps(s: int, e: int) -> bool:
        return b"\x01" in claimed[s:e]

    def _claim(s: int, e: int) -> None:
        claimed[s:e] = b"\x01" * (e - s)

    def _unclaimed_subspans(s: int, e: int) -> list[tuple[int, int]]:
        """R170b: contiguous unclaimed runs inside [s, e). A candidate that
        starts inside an already-claimed region (e.g. a UUID pattern that
        matched a span partly swallowed by an earlier PRIVATE KEY block) used
        to be dropped wholesale by the entropy fallback below — including any
        unclaimed tail that was itself a genuine secret. Splitting the
        candidate at claim boundaries lets each still-unclaimed run be judged
        on its own merits instead of silently disappearing."""
        spans = []
        i = s
        while i < e:
            if claimed[i]:
                i += 1
                continue
            j = i
            while j < e and not claimed[j]:
                j += 1
            spans.append((i, j))
            i = j
        return spans

    for name, pat in PATTERNS:
        guard = _LITERAL_GUARD.get(name)
        if guard is not None and not any(lit in text for lit in guard):
            continue
        # R450 (S2): /proc/<pid>/environ separates entries with NUL, not newline, so the line-anchored
        # "Env credential" pattern saw one giant line. Same length, so offsets stay valid.
        for m in pat.finditer(plain.replace("\0", "\n") if name == "Env credential" and "\0" in text else plain):
            s, e = m.span()
            if _overlaps(s, e):
                continue   # overlaps an earlier match — skip, don't double-count
            if name == "Env credential" and _is_code_value(m.group(0)):
                continue
            _claim(s, e)
            found.append(Match(name, s, e, text[s:e]))

    for m in _CANDIDATE_RE.finditer(plain):
        s, e = m.span()
        # R170b: a fully unclaimed candidate is judged as-is (the common,
        # cheap case); a partially-claimed one is split at claim boundaries
        # so an unclaimed tail/head still gets its own chance instead of
        # being dropped along with the whole span.
        subspans = [(s, e)] if not _overlaps(s, e) else _unclaimed_subspans(s, e)
        for cs, ce in subspans:
            token = text[cs:ce]
            if not token:
                continue
            if _is_hash_or_uuid(token):
                continue
            if _is_date_or_timestamp(token):
                continue   # dated filenames / timestamps are not secrets
            if _is_word_identifier(token):
                continue   # kebab/snake_case names: `double-Esc-within-2s`
            has_digit = any(c.isdigit() for c in token)
            has_lower = any(c.islower() for c in token)
            has_upper = any(c.isupper() for c in token)
            if not (has_digit and has_lower and has_upper):
                continue   # real tokens are mixed-case+digit; kills long slugs/paths
            if _shannon_entropy(token) < _ENTROPY_THRESHOLD:
                continue
            _claim(cs, ce)
            found.append(Match("High-entropy token", cs, ce, token))

    found.sort(key=lambda mm: mm.start)
    if allowlist:
        found = [m for m in found if hash_value(m.text) not in allowlist]
    return found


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
