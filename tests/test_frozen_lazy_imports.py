"""What the app loads or starts only at run time must work in packaged builds (#10484)."""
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


# Run a script with this Python, which a packaged app cannot do. Each is guarded or known.
SCRIPT_RUNNERS = {
    "castctl": "demo mode only; packaged builds have no demo",
    "daemon_launch": "packaged builds take the --core and LAN-check branches",
    "demo_launch": "demo mode only; packaged builds have no demo",
    "frozen_runtime": "chooses the packaged command itself",
    "karaoke_prepare": "needs what subtitle_engine installs; without it songs are never prepared",
    "link_sandbox_probe": "link sandbox (#9905)",
    "speech_install": "as subtitle_engine: only into a virtual environment, which a packaged app does not have",
    "subtitle_engine": "speech recognition cannot be installed into a packaged app",
    "update_action": "updates a source install",
    "update_installed": "updates a source install",
}


def test_no_new_code_starts_a_python_script_that_a_packaged_app_does_not_have():
    found = set()
    for path in SRC.glob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "sys.executable" not in text:
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, (ast.List, ast.Tuple)) and any(
                    ast.unparse(item).endswith("sys.executable") for item in node.elts):
                found.add(path.stem)
    assert found - set(SCRIPT_RUNNERS) == set(), "use frozen_runtime to start it (see cast_helper_command)"
