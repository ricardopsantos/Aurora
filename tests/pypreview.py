"""R710: the approval diff Python drew, kept as the reference for the core's."""
import difflib
from pathlib import Path

from aurora import rewind


def diff_preview(tool: str, args: dict) -> str:
    """A short unified diff for write/edit; empty for run_command. Must never
    raise: it runs inside the agent loop AFTER the assistant message (with
    its tool_use) is already in history — an exception here (binary target,
    permission error) would kill the turn and leave that tool_use dangling,
    poisoning every later request."""
    try:
        body = _diff_preview(tool, args)
    except Exception as e:
        body = f"[diff unavailable: {e.__class__.__name__}: {e}]"
    return _rewind_note(tool, args) + body


_PATH_TOOLS = ("write_file", "edit_file", "apply_patch")


def _rewind_note(tool: str, args: dict) -> str:
    """R130: warn, at the approval prompt, when a mutation lands OUTSIDE the
    tree /rewind can restore.

    R47 checkpoints the working tree before every approved mutation, but its
    work-tree is the cwd — so a write to `~/Desktop/x.md` or a sibling
    project is snapshotted by nothing, and `/rewind` silently cannot undo
    it. R30's system prompt actively pushes the model toward absolute and
    `~` paths, so this is a normal case, not an exotic one.

    Same principle as R95a: the approval prompt is what buys consent, so it
    must not imply an undo guarantee that doesn't exist. A note here, not a
    refusal — writing outside the project is legitimate; being told it is
    unrecoverable is the point. `run_command` is deliberately excluded: what
    a shell command touches isn't knowable from its arguments, so a note
    keyed on them would be guesswork in both directions."""
    if tool not in _PATH_TOOLS:
        return ""
    path = args.get("path", "")
    if not path or rewind.covers(path):
        return ""
    return ("[note: outside the checkpointed tree — /rewind cannot undo "
            "this write]\n")


def _raw_lines(path: Path) -> list[str]:
    """R324: the file as the write will see it — no universal-newline
    translation, so `\\r\\n` and a lone `\\r` are not folded into `\\n`."""
    with path.open("r", encoding="utf-8", newline="") as f:
        return f.read().split("\n")


def _diff_preview(tool: str, args: dict) -> str:
    if tool == "write_file":
        path = Path(args["path"]).expanduser()
        old = _raw_lines(path) if path.is_file() else []
        new = args.get("content", "").split("\n")
        d = difflib.unified_diff(old, new, "before", "after", lineterm="")
    elif tool == "edit_file":
        path = Path(args["path"]).expanduser()
        if not path.is_file():
            return "[new edit — file does not exist]"
        from tests.pytools import _read_for_edit
        text, _crlf = _read_for_edit(path)
        # R95a: honour replace_all. The preview must show what the edit will
        # ACTUALLY do — a fixed count of 1 here previewed one changed line
        # while `tools.edit_file(replace_all=True)` then changed every
        # occurrence, so the human approved a diff that wasn't the change.
        old, new = args.get("old", ""), args.get("new", "")
        count = -1 if args.get("replace_all") else 1
        # R324: the preview must not show a change the tool will refuse.
        n = text.count(old)
        after = None
        if n == 0:
            from tests.pypatch import whitespace_edit  # R457: as the tool will
            after = whitespace_edit(text, old, new)
            if after is None:
                return "[edit will fail: `old` not found — nothing changes]"
        if n > 1 and count == 1:
            return (f"[edit will fail: `old` occurs {n} times and replace_all "
                    "is not set — nothing changes]")
        d = difflib.unified_diff(
            text.split("\n"),
            (after if after is not None else text.replace(old, new, count)).split("\n"),
            "before", "after", lineterm="")
    elif tool == "apply_patch":
        path = Path(args["path"]).expanduser()
        if not path.is_file():
            return "[error: no such file — apply_patch requires an existing file]"
        # R97, same principle as R95a: show what the patch will ACTUALLY do,
        # by really parsing+applying it here — never the model's raw
        # submitted diff text verbatim, which may not match what apply()
        # will really produce (or may fail outright; that failure surfaces
        # to the human as the preview itself, via diff_preview()'s outer
        # exception guard, rather than only being discovered after approval)
        from tests import pypatch as patchmod
        from tests.pytools import _read_for_edit
        text, _crlf = _read_for_edit(path)
        hunks = patchmod.parse(args.get("diff", ""))
        new_text = patchmod.apply(text, hunks)
        d = difflib.unified_diff(text.split("\n"), new_text.split("\n"),
                                 "before", "after", lineterm="")
    else:
        return ""
    lines = list(d)
    if len(lines) > 60:
        lines = lines[:60] + [f"... (+{len(lines) - 60} more diff lines)"]
    return "\n".join(lines)
