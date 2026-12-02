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


def test_root_manual_link_targets_canonical_pdf():
    alias = ROOT / "Manual.pdf"
    canonical = ROOT / "docs" / "SmoothCast_Manual.pdf"
    assert canonical.is_file()
    # Windows checkouts with core.symlinks=false materialise a link as text.
    if alias.is_symlink():
        assert alias.resolve() == canonical.resolve()
    else:
        assert alias.read_text(encoding="utf-8") == "docs/SmoothCast_Manual.pdf"


def test_complete_manual_html_renders_without_pdf_dependencies():
    data = manual.parse(manual.SOURCE.read_text(encoding="utf-8"))
    markup = manual.document(data)
    assert markup.startswith("<!doctype html>")
    assert markup.endswith("</body></html>")
    assert 'class="unique-legend"' in markup
    assert "reference-divider" in markup
    assert markup.count('class="chapter ') == sum(len(part["chapters"]) for part in data["parts"])
