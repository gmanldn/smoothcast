"""CI GTK lanes are optional or non-blocking and only shrink (#961, #2007 step 8).

The required regression path (hosted portable lane) is GTK-free. Any job that installs
GTK/PyGObject or runs GTK-only tests must be listed here, carry the cutover marker, and be
non-blocking. Delete entries (never add) as lanes are removed at cutover.
"""
import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
GTK_MARKERS = ("install_gtk_import_deps", "gir1.2-gtk-4.0", "python3-gi", "import gi",
               "pygobject3")
# (file, job) -> how it is non-blocking. package.yml is packaging (step 9), not qualification.
OPTIONAL_LANES = {
    ("verify.yml", "import-budget"): "continue-on-error",
    ("portal-security.yml", "gtk-portal-smoke"): "continue-on-error",
    ("develop-regressions.yml", "selfhosted"): "vars.SELFHOSTED_GTK",
}
PACKAGING = {"package.yml", "flatpak.yml"}


def jobs(text):
    head, _, body = text.partition("\njobs:\n")
    parts = re.split(r"(?m)^  ([A-Za-z0-9_-]+):\n", body)
    return dict(zip(parts[1::2], parts[2::2]))


def test_every_gtk_job_is_a_declared_optional_lane():
    found = {}
    for path in sorted(WORKFLOWS.glob("*.yml")):
        if path.name in PACKAGING:
            continue
        for name, body in jobs(path.read_text("utf-8")).items():
            if any(marker in body for marker in GTK_MARKERS):
                found[(path.name, name)] = body
    assert set(found) <= set(OPTIONAL_LANES), set(found) - set(OPTIONAL_LANES)
    for key, body in found.items():
        assert OPTIONAL_LANES[key] in body, key


def test_gtk_lanes_are_marked_for_cutover_deletion():
    for (name, job), _how in OPTIONAL_LANES.items():
        text = (WORKFLOWS / name).read_text("utf-8")
        assert re.search(rf"  # GTK LANE[^\n]*(?:\n  #[^\n]*)*\n  {job}:", text), (name, job)


def test_verdict_does_not_require_the_gtk_lane():
    text = (WORKFLOWS / "develop-regressions.yml").read_text("utf-8")
    assert "skipped) echo \"GTK lane skipped" in text
    assert 'test "$SELFHOSTED"' not in text
