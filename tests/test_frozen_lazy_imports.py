"""Modules loaded by name must be listed for PyInstaller, or packaged builds lack them (#530)."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SPEC = ast.parse((ROOT / "packaging" / "SmoothCast.spec").read_text(encoding="utf-8"))


def strings(tree):
    return {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)}


def modules_loaded_only_by_name(entries):
    known = {path.stem for path in SRC.glob("*.py")}
    seen, todo, by_name = set(), list(entries), {}
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        tree = ast.parse((SRC / f"{name}.py").read_text(encoding="utf-8"))  # one at a time: they are large
        imported, dynamic = set(), False
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                imported.add(node.module.split(".")[0])
            elif isinstance(node, ast.Attribute) and node.attr == "import_module":
                dynamic = True
        todo += imported & known
        if dynamic:
            by_name.update(dict.fromkeys(strings(tree) & known, name))
    return {module: user for module, user in by_name.items() if module not in seen}


def test_every_module_loaded_by_name_is_in_the_packaged_app():
    missing = {module: user for module, user in modules_loaded_only_by_name(("frozen_entry", "portal")).items()
               if module not in strings(SPEC)}
    assert missing == {}, "add these to hiddenimports in packaging/SmoothCast.spec"
