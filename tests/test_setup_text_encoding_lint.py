"""Ratchet: text I/O under setup/ names its encoding (#265); Windows defaults to ANSI."""
import ast
import pathlib

SETUP = pathlib.Path(__file__).resolve().parents[1] / "setup"
ALLOWED = {("launch.py", "read_text")}  # /proc/<pid>/cgroup, Linux-only


def test_setup_text_io_names_an_encoding():
    bad = []
    for path in sorted(SETUP.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("read_text", "write_text")
                    and not any(k.arg == "encoding" for k in node.keywords)
                    and len(node.args) < (1 if node.func.attr == "read_text" else 2)
                    and (path.name, node.func.attr) not in ALLOWED):
                bad.append(f"{path.name}:{node.lineno}")
    assert not bad, f"pass encoding='utf-8': {bad}"
