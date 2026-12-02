"""Architecture guard — makes the UI/engine boundary executable, not just
documented. These tests fail if the engine ever grows a UI dependency, so you
can improve the engine or swap the UI without silently breaking the split.

The rule:
  ENGINE modules must not import any UI toolkit (prompt_toolkit) and must not
  do terminal I/O (input(), or print() to talk to a human). The engine reaches
  the outside world ONLY through frontend.Frontend and keystore.set_prompter.
"""

import ast
import pathlib

PKG = pathlib.Path(__file__).resolve().parent.parent / "aurora"

# Modules that ARE the UI or its wiring — exempt from the engine rule.
UI_MODULES = {"ui.py", "tui.py", "clipboard.py", "__main__.py"}
# Toolkits only a UI may import.
FORBIDDEN_IMPORTS = {"prompt_toolkit"}


def _engine_files():
    return [p for p in PKG.rglob("*.py") if p.name not in UI_MODULES]


def test_engine_never_imports_ui_toolkit():
    offenders = []
    for path in _engine_files():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            mod = None
            if isinstance(node, ast.Import):
                mod = node.names[0].name
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
            if mod and mod.split(".")[0] in FORBIDDEN_IMPORTS:
                offenders.append(f"{path.name}: imports {mod}")
    assert not offenders, "engine importing UI toolkit:\n" + "\n".join(offenders)


def test_engine_never_imports_concrete_ui_module():
    """Catches RELATIVE imports too (R90a). `from .ui import x` parses as
    module='ui', level=1 — an endswith('.ui') check on `module` alone never
    matched it, and exactly that import (engine.py reaching for
    ui.estimate_tokens) sat in the engine unnoticed while this test passed."""
    for path in _engine_files():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom):
                dotted = "." * (node.level or 0) + (node.module or "")
                assert not dotted.endswith((".ui", ".clipboard")), \
                    f"{path.name}:{node.lineno} imports a concrete UI module ({dotted})"
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.endswith((".ui", ".clipboard")), \
                        f"{path.name}:{node.lineno} imports a concrete UI module"


def test_engine_does_no_terminal_io():
    """No input() and no bare print() in engine modules — human interaction
    goes through the Frontend. (subprocess output isn't terminal I/O.)"""
    offenders = []
    for path in _engine_files():
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id in {"input", "print"}):
                offenders.append(f"{path.name}:{node.lineno} calls {node.func.id}()")
    assert not offenders, "engine doing terminal I/O:\n" + "\n".join(offenders)


def test_web_imports_core_only_via_service():
    """R394: aurora/web/ reaches the core only through aurora.service (the front-end
    contract). Relative imports are resolved too (the R90a lesson): `from .. import
    session`, `from ..session import X` and `from ..providers.base import Y` all count."""
    web = pathlib.Path(__file__).resolve().parent.parent / "aurora" / "web"
    offenders = []
    for path in sorted(web.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom):
                level, mod = node.level or 0, node.module or ""
                if level == 1:
                    continue                                  # sibling module inside aurora/web
                if level >= 2:
                    targets = [mod] if mod else [a.name for a in node.names]
                elif mod == "aurora" or mod.startswith("aurora."):
                    rest = mod[len("aurora."):] if mod != "aurora" else ""
                    targets = [rest] if rest else [a.name for a in node.names]
                else:
                    continue                                  # stdlib / third party
                for t in targets:
                    if t.split(".")[0] not in ("service", "web"):
                        offenders.append(f"{path.name}:{node.lineno} imports core module {t!r}")
            elif isinstance(node, ast.Import):
                for a in node.names:
                    if a.name.startswith("aurora.") and a.name.split(".")[1] not in ("service", "web"):
                        offenders.append(f"{path.name}:{node.lineno} imports {a.name}")
    assert not offenders, "aurora/web must import the core only via aurora.service:\n" + "\n".join(offenders)


def test_only_turncore_names_the_core_implementation():
    """R701: the core can be replaced: everything else reaches it through turncore.TurnCore."""
    offenders = []
    for path in PKG.rglob("*.py"):
        if path.name in ("turncore.py", "rustcore.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            names = [a.name for a in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) else []
            if isinstance(node, ast.ImportFrom):
                names.append(node.module or "")
            offenders += [f"{path.name}:{node.lineno}" for n in names if n.split(".")[-1] == "rustcore"]
    assert not offenders, offenders


def test_the_core_never_imports_a_front_end():
    """R701: nor does the core adapter know any screen: it speaks through agent.AgentCallbacks."""
    for name in ("turncore.py", "rustcore.py", "agent.py"):
        for node in ast.walk(ast.parse((PKG / name).read_text())):
            names = [a.name for a in node.names] if isinstance(node, (ast.Import, ast.ImportFrom)) else []
            if isinstance(node, ast.ImportFrom):
                names.append(node.module or "")
            for n in names:
                assert not {"ui", "tui", "web", "headless", "prompt_toolkit"} & set(n.split(".")), f"{name}:{node.lineno}"


def test_no_screen_or_engine_code_knows_what_the_core_is_made_of():
    """R701: "Rust", its binary and its build folders appear only in rustcore.py and turncore.py (and the extension
    host, which is the core's own helper)."""
    import re
    front = [PKG / n for n in ("ui.py", "tui.py", "headless.py", "__main__.py", "frontend.py", "service.py", "engine.py",
                               "agent.py")] + sorted((PKG / "web").glob("*.py"))
    bad = [f"{p.name}:{n}" for p in front for n, line in enumerate(p.read_text().splitlines(), 1)
           if re.search(r"\bRust\b|aurora[-_]rs|AURORA_RS|rustcore|/(release|debug)/", line)]
    assert not bad, bad
