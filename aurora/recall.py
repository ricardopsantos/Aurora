# summary: ranks past chats for the session_search / session_read tools (R698); reads the session logs, writes nothing.
"""R698: find past chats by what was said in them, so the model can look up earlier work.

The ranking follows AgenticContext's memory-find: what the user asked (and the chat's title) weighs more than the
replies, rare words weigh more than common ones, a chat missing a word is still listed after the full matches, and a
word found nowhere is corrected when one edit away from a known one. `/search` (R161) is not changed."""

import math
import re
import unicodedata
from collections import Counter
from datetime import datetime

from . import secrets as _secrets
from . import session as _session

MAX_TURN = 20_000          # characters kept of one message
MAX_CHAT = 2_000_000       # characters kept of one chat, the newest ones
MAX_HITS = 10
MAX_READ = 12_000          # characters one session_read returns
_WEIGHT = {"user": 3.0, "assistant": 1.0}
_K1, _B = 1.2, 0.75
_WORD = re.compile(r"[a-z0-9_]+(?:[.-][a-z0-9_]+)*")
_STOP = frozenset("a an and are about be but can could did do does for from had has have how i in is it last me my of "
                  "on or our that the them then there they this time to us was we were what when where which who why "
                  "with you your".split())
_EVENTS = {"user", "assistant", "clear", "web_retry"}
_CACHE: dict[str, tuple] = {}


def _fold(text: str) -> str:
    """Lower case without accents."""
    return "".join(c for c in unicodedata.normalize("NFKD", text.lower()) if not unicodedata.combining(c))


def _clip(text: str) -> str:
    """At most MAX_TURN characters, cut between words: half a secret has no shape left to mask."""
    return text if len(text) <= MAX_TURN else text[:MAX_TURN].rsplit(None, 1)[0]


def _words(folded: str) -> list[str]:
    out = []
    for w in _WORD.findall(folded):
        out.append(w)
        if "." in w or "-" in w:
            out += re.split(r"[.-]", w)
    return out


def turns(sid: str) -> list[tuple[str, str]]:
    """(role, text) of one chat as it stands: nothing from before a forgetting /clear, no retried prompt, no bootstrap.
    Only user and assistant records are read, so tool output, thinking, notes and bash-mode output cannot get in."""
    out: list[tuple[str, str]] = []
    marks: list[int] = []
    skip = False
    for r in _session.Session(sid).iter_records(events=_EVENTS):
        ev, text = r.get("event"), r.get("text")
        if ev == "clear":
            if r.get("forget"):
                out, marks, skip = [], [], False
        elif ev == "web_retry":
            if marks:
                del out[marks.pop():]
        elif ev == "user":
            skip = bool(r.get("bootstrap"))
            if not skip and isinstance(text, str):
                marks.append(len(out))
                out.append(("user", _clip(_session._BLOCKS.sub("", text))))
        elif ev == "assistant" and not skip and isinstance(text, str) and text:
            out.append(("assistant", _clip(text)))
    total = 0
    for i in range(len(out) - 1, -1, -1):
        total += len(out[i][1])
        if total > MAX_CHAT:
            return out[i + 1:]
    return out


def _doc(sid: str, mtime: float) -> tuple:
    """(term counts per role, length per role) of one chat, cached until its log changes."""
    hit = _CACHE.get(sid)
    if hit and hit[0] == mtime:
        return hit[1]
    tf = {"user": Counter(), "assistant": Counter()}
    for role, text in turns(sid):
        tf[role].update(_words(_fold(text)))
    doc = (tf, {r: sum(c.values()) for r, c in tf.items()})
    _CACHE[sid] = (mtime, doc)
    return doc


def _one_edit(a: str, b: str) -> bool:
    """One wrong, missing or extra character, or two swapped."""
    if abs(len(a) - len(b)) > 1 or a == b:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    if len(a) == len(b):
        return a[i + 1:] == b[i + 1:] or (a[i:i + 2] == b[i:i + 2][::-1] and a[i + 2:] == b[i + 2:])
    longer, shorter = (a, b) if len(a) > len(b) else (b, a)
    return longer[i + 1:] == shorter[i:]


def _count(counter: Counter, word: str) -> int:
    """How often `word` occurs; a word of 4 characters or more also matches as the start of a longer one."""
    n = counter.get(word, 0)
    if len(word) > 3:
        n += sum(c for w, c in counter.items() if w != word and w.startswith(word))
    return n


def _terms(query: str) -> list[str]:
    words = list(dict.fromkeys(_WORD.findall(_fold(query))))
    return [w for w in words if w not in _STOP] or words


def search(query: str, limit: int = 5, exclude=(), titles=None) -> tuple[list[dict], dict[str, str]]:
    """Best chats for `query`, and the spelling corrections made. Each hit: id, when, title, missing, snippets."""
    terms = _terms(query)[:12]
    titles, exclude = titles or {}, set(exclude)
    mts = {s: m for s, m in _session._session_mtimes().items() if s not in exclude}
    for gone in set(_CACHE) - set(mts) - exclude:
        del _CACHE[gone]
    docs = {}
    for sid, mt in mts.items():
        try:
            tf, length = _doc(sid, mt)
        except OSError:
            continue
        extra = Counter(_words(_fold(titles.get(sid, ""))))
        if extra:
            tf = {"user": tf["user"] + extra, "assistant": tf["assistant"]}
            length = {**length, "user": length["user"] + sum(extra.values())}
        if any(length.values()):
            docs[sid] = (tf, length)
    if not terms or not docs:
        return [], {}
    counts = {t: {s: {r: _count(d[0][r], t) for r in _WEIGHT} for s, d in docs.items()} for t in terms}
    fixed: dict[str, str] = {}
    vocab: Counter | None = None
    for t in list(terms):
        if len(t) < 4 or any(any(c.values()) for c in counts[t].values()):
            continue
        if vocab is None:
            vocab = Counter()
            for tf, _ in docs.values():
                vocab.update(tf["user"])
                vocab.update(tf["assistant"])
        near = [w for w in vocab if len(w) > 2 and _one_edit(t, w)]
        if near:
            best = min(near, key=lambda w: (-vocab[w], w))
            fixed[t] = best
            counts[best] = {s: {r: _count(d[0][r], best) for r in _WEIGHT} for s, d in docs.items()}
    terms = list(dict.fromkeys(fixed.get(t, t) for t in terms))
    n = len(docs)
    avg = {r: (sum(d[1][r] for d in docs.values()) / n) or 1 for r in _WEIGHT}
    rows = []
    for sid, (_, length) in docs.items():
        score, missing = 0.0, []
        for t in terms:
            c = counts[t][sid]
            x = sum(w * c[r] / (1 - _B + _B * length[r] / avg[r]) for r, w in _WEIGHT.items() if c[r])
            if not x:
                missing.append(t)
                continue
            df = sum(1 for v in counts[t].values() if any(v.values()))
            score += math.log(1 + (n - df + 0.5) / (df + 0.5)) * x / (_K1 + x)
        have = len(terms) - len(missing)
        if have == 0 or have * 2 < len(terms):     # under half of the words is noise
            continue
        rows.append((bool(missing), -score * have / len(terms), -mts[sid], sid, missing))
    rows.sort()
    out = []
    for _, _, _, sid, missing in rows[:max(1, min(limit, MAX_HITS))]:
        out.append({"id": sid, "when": datetime.fromtimestamp(mts[sid]).strftime("%Y-%m-%d %H:%M"),
                    "title": _clean(titles.get(sid, "")), "missing": missing,
                    "snippets": _snippets(sid, [t for t in terms if t not in missing])})
        if not out[-1]["title"]:
            first = next((t for r, t in turns(sid) if r == "user"), "")
            out[-1]["title"] = " ".join(_clean(first).split())[:60]
    return out, fixed


def _clean(text: str) -> str:
    return _secrets.redact(text, _secrets.scan(text))


def _snippets(sid: str, terms: list[str], want: int = 2) -> list[dict]:
    """The messages holding the most of the words, with the place in the chat session_read takes."""
    scored = []
    for i, (role, text) in enumerate(turns(sid)):
        low = _fold(text)
        ws = Counter(_words(low))
        n = sum(1 for t in terms if _count(ws, t))
        if n:
            scored.append((-n, role != "user", i, role, text, low))
    out = []
    for _, _, i, role, text, low in sorted(scored)[:want]:
        text = _clean(text)                     # masked BEFORE the cut, so half a secret cannot show
        low = text.lower()
        at = min((p for p in (low.find(t) for t in terms) if p >= 0), default=0)
        start = max(0, at - 80)
        cut = " ".join(text[start:start + 260].split())
        out.append({"at": i, "role": role,
                    "text": ("…" if start else "") + cut + ("…" if start + 260 < len(text) else "")})
    return out


def read(sid: str, at: int = 0, count: int = 6) -> str | None:
    """Messages `at`… of a chat, secrets masked, capped; None when there is nothing to read."""
    ts = turns(sid)
    if not ts:
        return None
    at = max(0, min(at, len(ts) - 1))
    out, size = [], 0
    for i in range(at, min(len(ts), at + max(1, min(count, 20)))):
        body = _clean(ts[i][1])
        room = MAX_READ - size
        if len(body) > room:
            out.append(f"[{i}] {ts[i][0]}: {body[:room]}\n[cut]")
            break
        out.append(f"[{i}] {ts[i][0]}: {body}")
        size += len(body)
    return f"messages {at} to {at + len(out) - 1} of 0 to {len(ts) - 1}\n\n" + "\n\n".join(out)


def mode(runtime) -> str:
    """off | local | all; anything unknown is the careful one."""
    v = (runtime or {}).get("session_recall", "local")
    if v is False:                  # YAML reads a bare `off` as false
        return "off"
    v = str(v).strip().lower()
    return v if v in ("off", "all") else "local"


def live_state(engine) -> dict:
    """The live session id and whether recall is allowed for the model in use."""
    from .service import provider_is_local
    m = mode(engine.runtime)
    ok = m == "all" or (m == "local" and provider_is_local(engine.cfg, str((engine.current or {}).get("provider") or "")))
    return {"session": engine.session.id, "allowed": ok}
