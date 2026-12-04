"""MainWindow's controller ``install`` calls must match each install signature (#690).

A mis-passed argument only failed at GTK window build time, so check it headlessly.
"""
import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def _install_params() -> dict[str, tuple[int, int]]:
    """Class name -> (required, max) positional args after ``window`` for its ``install``."""
    found = {}
    for path in sorted(SRC.glob("*.py")):
        for cls in ast.walk(ast.parse(path.read_text())):
            if not isinstance(cls, ast.ClassDef):
                continue
            for fn in cls.body:
                if isinstance(fn, ast.FunctionDef) and fn.name == "install":
                    args = fn.args.args[2:]  # drop cls, window
                    found[cls.name] = (len(args) - len(fn.args.defaults), len(args))
    return found


def test_main_window_install_calls_match_signatures():
    params = _install_params()
    tree = ast.parse((SRC / "cast_control.py").read_text())
    calls = [n for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
             and n.func.attr == "install" and isinstance(n.func.value, ast.Name)]
    assert calls
    for call in calls:
        name = call.func.value.id
        assert name in params, f"{name}.install not found in src"
        extra = len(call.args) - 1  # first arg is the window
        low, high = params[name]
        assert low <= extra <= high and not call.keywords, f"{name}.install called with {extra} extra args, accepts {low}..{high}"
