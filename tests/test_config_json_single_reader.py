"""Only the shared readers may parse config.json directly (#5761).

Two loaders disagreeing about one file (a BOM, the locale encoding, a size cap) silently
turned a user's hand-edited settings into defaults in one module but not another. New code
reads config.json through config_read.read_config or config_control.load_file.
"""
import re
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"
SHARED = {"config_read.py", "config_control.py"}
# module -> why it may still parse the file itself
ALLOWED = {
    "streamer.py": "owned by another worker; hls_port only, falls back to the default port",
    "demo_mode.py": "disposable demo profile written by demo_runtime; must fail closed when absent",
    "demo_runtime.py": "reads back the demo profile it just created before rewriting it",
}
PATTERN = re.compile(
    r"json\.loads?\(.*(config\.json|config_path\(\)|config_file)")


def _offenders():
    found = []
    for path in sorted(SRC.glob("*.py")):
        if path.name in SHARED or path.name in ALLOWED:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if PATTERN.search(line):
                found.append(f"{path.name}:{number}: {line.strip()}")
    return found


def test_no_module_parses_config_json_outside_the_shared_readers():
    assert _offenders() == []


def test_the_guard_recognises_the_historic_raw_readers():
    sample = 'raw = json.loads((path or config_path()).read_text())'
    assert PATTERN.search(sample)
    assert PATTERN.search('json.loads(config_file.read_text(encoding="utf-8"))')
    assert not PATTERN.search("raw = config_read.read_config(config_path())")


def test_allowlisted_modules_still_exist():
    for name in ALLOWED:
        assert (SRC / name).is_file(), f"{name} no longer exists: drop it from ALLOWED"
