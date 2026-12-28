"""Manual layout and editorial markers must survive source edits."""
from pathlib import Path
import importlib.util

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("build_manual", ROOT / "scripts" / "build_manual.py")
assert SPEC and SPEC.loader
manual = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manual)


def test_manual_distinguishes_guide_and_reference():
    lines = ["#### Selected feature [unique]", "A specific combination.", "#### Ordinary", "Standard feature."]
    guide = manual._chapter(1, "Part I", "Experience", lines, cards=True)
    reference = manual._chapter(2, "Part II", "Reference", lines, cards=False)
    assert guide.count('class="unique-badge"') == 1
    assert guide.count("unique-feature") == 1
    assert " [unique]" not in guide
    assert "unique-feature" not in reference and "unique-badge" not in reference
    assert "Selected feature" in reference and "Standard feature." in reference
    assert "@page guide-page" in manual.CSS and "@page reference-page" in manual.CSS
    assert "counter(ref-topic" in manual.CSS


def test_manual_markers_are_editorial_and_guide_only():
    data = manual.parse(manual.SOURCE.read_text(encoding="utf-8"))
    assert len(data["parts"]) == 2
    guide, reference = data["parts"]
    tags = [line for chapter in guide["chapters"] for line in chapter["lines"]
            if line.endswith(manual._UNIQUE_MARKER)]
    assert tags and all(line.startswith("#### ") for line in tags)
    assert not any(line.endswith(manual._UNIQUE_MARKER)
                   for chapter in reference["chapters"] for line in chapter["lines"])
    assert len(reference["chapters"]) >= 17


def test_manual_pdf_is_canonical_and_tree_has_no_links():
    # The self-updater refuses archives containing links (setup/managed_archive.py),
    # so a tracked symlink such as a root Manual.pdf alias blocks every update (#2295).
    assert (ROOT / "docs" / "SmoothCast_Manual.pdf").is_file()
    assert not (ROOT / "Manual.pdf").exists() and not (ROOT / "Manual.pdf").is_symlink()
    import subprocess
    try:
        listing = subprocess.run(["git", "-C", str(ROOT), "ls-files", "-s"],
                                 capture_output=True, text=True, check=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return  # not a git checkout (e.g. an installed generation)
    links = [line.split("\t", 1)[1] for line in listing.splitlines()
             if line.startswith(("120000 ", "160000 "))]
    assert not links, f"tracked links/gitlinks break self-update archives: {links}"


def test_complete_manual_html_renders_without_pdf_dependencies():
    data = manual.parse(manual.SOURCE.read_text(encoding="utf-8"))
    markup = manual.document(data)
    assert markup.startswith("<!doctype html>")
    assert markup.endswith("</body></html>")
    assert 'class="unique-legend"' in markup
    assert "reference-divider" in markup
    assert 'data-sc-scene="manual-cover"' in markup
    assert 'data-sc-scene="manual-back"' in markup
    assert "__SCENE_ACCENT__" not in markup
    assert markup.count('class="chapter ') == sum(len(part["chapters"]) for part in data["parts"])


def test_manual_is_rebuilt_for_minor_and_major_bumps_but_not_patches():
    """A MAJOR.MINOR bump must ship a re-rendered PDF; PATCH bumps never touch it."""
    import json
    import sys

    sys.path.insert(0, str(ROOT / "src"))
    import version

    current = f"{version.MAJOR}.{version.MINOR}"
    stamp = json.loads(manual.STAMP.read_text(encoding="utf-8"))["edition"]
    def edition(text):
        return tuple(int(part) for part in text.split("."))

    # A manual prepared for the next MAJOR.MINOR may land before the bump; an older one is stale.
    assert edition(stamp) >= edition(current), (
        f"docs/SmoothCast_Manual.pdf is for {stamp} but the app is {current}: update the manual "
        "text and run `python3 scripts/build_manual.py` (PATCH bumps do not need this)")
    written = manual.parse(manual.SOURCE.read_text(encoding="utf-8"))["version"]
    assert edition(manual.edition_of(written)) >= edition(current)
    assert manual.edition_of("v2.5.56") == manual.edition_of("v2.5.99") == "2.5"
