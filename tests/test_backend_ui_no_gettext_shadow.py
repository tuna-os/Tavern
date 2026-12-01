"""Regression for tuna-os/Tavern#401: no function in backend_ui.py may bind
``_`` locally, which makes every earlier ``_("...")`` an UnboundLocalError."""
import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "backend_ui.py"


def test_no_function_assigns_gettext_alias():
    tree = ast.parse(SRC.read_text())
    offenders = [
        (fn.name, n.lineno)
        for fn in ast.walk(tree)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        for n in ast.walk(fn)
        if isinstance(n, ast.Name) and n.id == "_" and isinstance(n.ctx, ast.Store)
    ]
    assert offenders == []
