"""Cheap release-edition gate: no PDF rendering, browser or app runtime."""
import importlib.util
import json
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("manual_edition_builder", ROOT / "scripts" / "build_manual.py")
assert SPEC and SPEC.loader
manual = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manual)


def test_repository_manual_edition_agrees_with_app():
    sys.path.insert(0, str(ROOT / "src"))
    from version_parse import parse_version_text

    version_path = ROOT / "src" / "version.py"
    app = parse_version_text(version_path.read_text(encoding="utf-8"))
    assert app is not None
    written = manual.parse(manual.SOURCE.read_text(encoding="utf-8"))["version"]
    stamp = json.loads(manual.STAMP.read_text(encoding="utf-8"))["edition"]
    assert manual.validate_manual_edition(app, written, stamp) == stamp


@pytest.mark.parametrize("app,written,stamp", [
    ("2.8.670", "v2.8.x", "2.8"),
    ("2.8.671", "v2.9.x", "2.9"),
    ("2.9.0", "v2.9.x", "2.9"),
    ("2.10.0", "v2.10.x", "2.10"),
])
def test_matching_current_or_prepared_edition_is_valid(app, written, stamp):
    assert manual.validate_manual_edition(app, written, stamp) == stamp


@pytest.mark.parametrize("app,written,stamp", [
    ("2.9.0", "v2.8.x", "2.8"),
    ("2.8.0", "v2.9.x", "2.8"),
    ("2.8.0", "v2.8.x", "2.9"),
    ("2.10.0", "v2.9.x", "2.9"),
    ("2.8.0", "v2.9.x", "2.9.0"),
    ("2.8.0", "v2.9.x", None),
])
def test_stale_or_inconsistent_edition_is_refused(app, written, stamp):
    with pytest.raises(ValueError, match="manual"):
        manual.validate_manual_edition(app, written, stamp)
