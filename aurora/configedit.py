# summary: R427 — the raw config.yaml / config.local.yaml editor's core: hide secret values for display, put them back on save (refusing when one moved), validate YAML and the config's shape with line numbers, back up and write.
"""R427: edit config.yaml (and config.local.yaml) as raw text from the web page.

The page never sees a key: `redact` swaps every secret value for HIDDEN, `restore` puts the
real value back for each HIDDEN still at the same place (same key path, same occurrence) and
refuses the save when one has no original — so a key is never written as the text «hidden»
and never silently lost. `validate` checks YAML syntax (line and column) and the shape Aurora
needs. `save` keeps a backup (the last BACKUPS) and writes atomically."""
import hashlib
import os
import re
import time
from pathlib import Path

import yaml

HIDDEN = "«hidden»"
BACKUPS = 5
BAK_TAG = ".aurora-bak-"          # not ".bak-": hand-made backups like config.yaml.bak-20261102 are never pruned
_SECRET = re.compile(r"(^|[_-])(api[_-]?key|key|token|secret|password|passwd|pass|pwd|authorization|cookie)$", re.I)
_NOT_SECRET = re.compile(r"([_-])(env|fetch|file|path|url)$", re.I)
_KEY = r"[\"']?(?P<key>[A-Za-z_][\w-]*)[\"']?\s*:"
# the value: a whole quoted string (it may hold ` #`), else everything up to a comment (`#` after a space)
_LINE = re.compile(r"^(?P<lead>\s*(?:-\s+)*)" + _KEY + r"(?P<sp>\s+)(?P<val>\"(?:[^\"\\\n]|\\.)*\"(?=\s*(?:#|$))"
                   r"|'(?:[^'\n]|'')*'(?=\s*(?:#|$))|(?:[^#\n]|(?<=\S)#)*?)(?P<tail>\s+#.*)?\s*?\n?$")
_BLOCK = re.compile(r"^[|>][-+0-9]*$")


class ConfigError(Exception):
    def __init__(self, msg: str, line: int | None = None, column: int | None = None):
        super().__init__(msg)
        self.line, self.column = line, column


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _secret_key(k: str) -> bool:
    return bool(_SECRET.search(k)) and not _NOT_SECRET.search(k)


# R511: secrets inside an ordinary value: a URL's password (`https://user:PASS@host`), a secret-named query value
# (`?token=X`) and a secret-named `--flag=X` in a command or its arguments. R661: `NAME_TOKEN=X`, `--token X`,
# `Bearer X`.
_SECRET_WORD = r"(?:api[_-]?key|key|token|secret|password|passwd|pass|pwd|pat|sig|signature|auth)"
_FLAG = r"--?(?:[\w-]*-)?(?:api[_-]?key|key|token|secret|password|passwd)"
_VALUE = r"([^\s'\",\]}]+)"
_INLINE = (re.compile(r"://[^/\s:@'\"]*:([^@/\s'\"]+)@"),
           re.compile(r"[?&][\w.-]*" + _SECRET_WORD + r"=([^&#\s'\",\]]+)", re.I),
           re.compile(r"(?:^|[\s\[,'\"])--?[\w-]*" + _SECRET_WORD + r"=([^\s'\",\]]+)", re.I),
           re.compile(r"(?:^|[\s\[,'\"])(?:[A-Za-z0-9]+_)*(?:api_?key|key|token|secret|password|passwd|pwd)="
                      + _VALUE, re.I),
           re.compile(r"(?:^|[\s\[,'\"])" + _FLAG + r"(?:\s+|['\"]\s*,\s*['\"]?)(?!-)" + _VALUE, re.I),
           re.compile(r"\bBearer\s+([A-Za-z0-9._~+/=-]{6,}|" + HIDDEN + ")"))
_BARE_FLAG = re.compile(r"^[\"']?" + _FLAG + r"[\"']?$", re.I)


def _inline(val: str):
    """(start, end) of each secret inside `val` (R511), left to right, never overlapping. A «hidden» already there
    is found too, so `restore` puts the value back at the same place."""
    out: list = []
    for st, en in sorted({(m.start(1), m.end(1)) for rx in _INLINE for m in rx.finditer(val)}):
        if out and st < out[-1][1]:
            out[-1] = (out[-1][0], max(en, out[-1][1]))
        else:
            out.append((st, en))
    return out


_FLOW = re.compile(r"""["']?(?P<k>[A-Za-z_][\w-]*)["']?\s*:\s*"""
                   r"""(?P<v>"(?:[^"\\]|\\.)*"|'(?:[^']|'')*'|[^,}\]\s{\[][^,}]*?)\s*(?=[,}])""")


def _walk(text: str):
    """(line index, (path, occurrence), start, end) for each secret value: `key: value` lines, keys inside a
    one-line `{a: 1, api_key: x}` mapping, and (R661) the further lines of a secret value written over several.
    path = the ancestor keys by indentation plus the key; occurrence = how many times that path was seen before
    (list entries repeat paths)."""
    stack, seen = [], {}
    more = None            # (indent, path) of a secret key whose value goes on in deeper lines
    flagged = False        # the last list item was `--token`: this one is its value

    def hit(path):
        n = seen.get(path, 0)
        seen[path] = n + 1
        return (path, n)

    def inside(val, base, path):
        taken = []
        if val.lstrip().startswith(("{", "[")):
            for fm in _FLOW.finditer(val):
                if _secret_key(fm.group("k")):
                    taken.append((fm.start("v"), fm.end("v")))
                    yield hit(path + (fm.group("k"),)), base + fm.start("v"), base + fm.end("v")
        for st, en in _inline(val):                               # R511: secrets inside any other value
            if not any(st < e and s < en for s, e in taken):
                yield hit(path + ("inline",)), base + st, base + en

    for i, ln in enumerate(text.splitlines(keepends=True)):
        s = ln.strip()
        if more:
            indent, mpath, block = more
            deeper = len(ln) - len(ln.lstrip()) > indent
            if not s:
                continue
            if deeper and (block or not (s.startswith(("#", "- ")) or re.match(_KEY + r"(\s|$)", s))):
                st = len(ln) - len(ln.lstrip())
                yield i, hit(mpath + ("more",)), st, st + len(s)
                continue
            more = None
        if not s or s.startswith("#"):
            continue
        m = re.match(r"^(\s*(?:-\s+)*)" + _KEY, ln)
        if not m:
            lm = re.match(r"^\s*-\s+(?P<val>(?:[^#\n]|(?<=\S)#)*)", ln)        # R511: a list item that is a plain value
            if lm:
                base, val = lm.start("val"), lm.group("val").rstrip()
                path = tuple(k for _, k in stack) + ("-",)
                if flagged and val:
                    yield i, hit(path + ("flag",)), base, base + len(val)
                else:
                    for h in inside(val, base, path):
                        yield (i, *h)
                flagged = bool(_BARE_FLAG.match(val))
            continue
        flagged = False
        ind = len(m.group(1))
        while stack and stack[-1][0] >= ind:
            stack.pop()
        stack.append((ind, m.group("key")))
        path = tuple(k for _, k in stack)
        secret = _secret_key(m.group("key"))
        lm = _LINE.match(ln)
        if not lm:
            if secret:
                more = (ind, path, False)
            continue
        val = lm.group("val")
        base = lm.start("val")
        if secret and not val.lstrip().startswith("{"):
            block = bool(_BLOCK.match(val.strip()))
            more = (ind, path, block or bool(val.strip()))
            if val.strip() and not block:
                yield i, hit(path), base, base + len(val.rstrip())
            continue
        for h in inside(val, base, path):
            yield (i, *h)


def _replace(text: str, subs) -> str:
    """subs: (line, start, end, new) — applied right to left within each line."""
    lines = text.splitlines(keepends=True)
    for i, st, en, new in sorted(subs, key=lambda x: (x[0], -x[1])):
        lines[i] = lines[i][:st] + new + lines[i][en:]
    return "".join(lines)


def redact(text: str) -> str:
    lines = text.splitlines(keepends=True)
    return _replace(text, [(i, st, en, HIDDEN) for i, _p, st, en in _walk(text) if lines[i][st:en].strip() != HIDDEN])


def restore(new_text: str, original: str) -> str:
    """Every HIDDEN in `new_text` gets the original value of the same key path back."""
    olines = original.splitlines(keepends=True)
    orig = {p: olines[i][st:en] for i, p, st, en in _walk(original)}
    lines = new_text.splitlines(keepends=True)
    subs = []
    for i, p, st, en in _walk(new_text):
        if lines[i][st:en].strip() != HIDDEN:
            continue
        if p not in orig:
            raise ConfigError(f"line {i + 1}: {p[0][-1]} shows {HIDDEN} but has no saved value at this place "
                              "(was it moved or renamed?); type the value or put it back where it was", i + 1, st + 1)
        subs.append((i, st, en, orig[p]))
    out = _replace(new_text, subs)
    if HIDDEN in out:
        n = out[:out.index(HIDDEN)].count("\n") + 1
        raise ConfigError(f"line {n}: {HIDDEN} is not a value Aurora can put back here", n, 1)
    return out


def parse(text: str, name: str) -> dict:
    try:
        d = yaml.safe_load(text)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)
        line, col = (mark.line + 1, mark.column + 1) if mark else (None, None)
        what = getattr(e, "problem", None) or str(e).splitlines()[0]
        raise ConfigError(f"{name}: not valid YAML" + (f" at line {line}, column {col}" if line else "") + f": {what}", line, col)
    if d is None:
        d = {}
    if not isinstance(d, dict):
        raise ConfigError(f"{name}: the top level must be keys and values (a mapping)", 1, 1)
    return d


def check_shape(merged: dict, current: tuple | None) -> list[str]:
    """What Aurora needs from the (merged) config; [] when fine."""
    errs = []
    provs = merged.get("providers")
    if provs is not None and not isinstance(provs, dict):
        errs.append("providers: must be keys (one per provider), not a list or a value")
        provs = {}
    provs = provs or {}
    for name, p in provs.items():
        if p is not None and not isinstance(p, dict):
            errs.append(f"providers.{name}: must be keys and values (base_url, api_key_env, …)")
    models = merged.get("models")
    if models is not None and not isinstance(models, list):
        errs.append("models: must be a list (each entry starts with '- ')")
        models = []
    for i, m in enumerate(models or [], 1):
        if not isinstance(m, dict):
            errs.append(f"models entry {i}: must be keys and values (provider, model, …)")
            continue
        if not m.get("model") or not isinstance(m.get("model"), str):
            errs.append(f"models entry {i}: needs a model name")
        if not m.get("provider"):
            errs.append(f"models entry {i} ({m.get('model')}): needs a provider")
        elif m.get("provider") not in provs:
            errs.append(f"models entry {i} ({m.get('model')}): provider {m.get('provider')!r} is not under providers:")
    for key in ("runtime", "skills"):
        if merged.get(key) is not None and not isinstance(merged.get(key), dict):
            errs.append(f"{key}: must be keys and values")
    if current and isinstance(models, list) and not any(
            isinstance(m, dict) and (m.get("provider"), m.get("model")) == current for m in models):
        errs.append(f"the model in use ({current[1]}, {current[0]}) is no longer in models:; switch to another model first")
    return errs


def backup_and_write(path: Path, text: str, write_atomic) -> str | None:
    """Keep a copy of the current file (the newest BACKUPS are kept), then write. Returns the backup's name."""
    bak = None
    if path.is_file():
        bak = path.with_name(path.name + BAK_TAG + time.strftime("%Y%m%d-%H%M%S"))
        n = 1
        while bak.exists():
            n += 1
            bak = path.with_name(path.name + BAK_TAG + time.strftime("%Y%m%d-%H%M%S") + f"-{n}")
        # R594: owner-only, like the live file (write_atomic's mkstemp makes it 0600). `write_bytes` left the
        # copy at the umask's 0644/0664, so a config holding a key had world-readable backups beside it.
        fd = os.open(bak, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(path.read_bytes())
        olds = sorted(path.parent.glob(path.name + BAK_TAG + "*"))
        for old in olds[:-BACKUPS]:
            try:
                old.unlink()
            except OSError:
                pass
    write_atomic(path, text)
    return bak.name if bak else None
