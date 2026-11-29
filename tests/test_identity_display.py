"""The running build must always show version, commit date and two-word name (#623, #580).

Guards every surface: GTK header, web room pages, installer report, installed-copy markers.
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "setup")]

import commit_identity  # noqa: E402
import install_summary  # noqa: E402

FULL = re.compile(r"^v\d+\.\d+\.\d+ - \d{4}-\d{2}-\d{2} \d{4} - [A-Z][A-Za-z]+-[A-Z][A-Za-z]+$")
SHA = "a" * 40


def test_every_codename_is_two_words():
    words = {f"{a}-{w}" for a in commit_identity.ADJECTIVE_NAMES for w in commit_identity.WEAPON_NAMES}
    assert all(re.fullmatch(r"[A-Z][A-Za-z]+-[A-Z][A-Za-z]+", n) for n in words)


def test_display_label_has_version_date_and_name_for_all_codename_shapes():
    for i in range(0, 4096, 37):
        rev = f"{i:040x}"
        label = commit_identity.display_label("v2.3.470", rev, "2026-11-28 1950")
        assert FULL.match(label), label


def test_label_degrades_to_version_only_without_a_revision_never_garbage():
    assert commit_identity.display_label("v2.3.470", None, "2026-11-28 1950") == "v2.3.470"


def _install(tmp_path, *, date="2026-11-28 1950", sha=SHA):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / ".smoothcast-build").write_text(sha + "\n" + (date + "\n" if date else ""))
    (tmp_path / "src" / "version.py").write_text((ROOT / "src" / "version.py").read_text())
    for name in ("commit_identity.py",):
        (tmp_path / "src" / name).write_text((ROOT / "src" / name).read_text())
    return tmp_path


def test_installed_copy_marker_gives_full_label_in_a_fresh_process(tmp_path):
    root = _install(tmp_path)
    code = ("import sys;sys.path.insert(0,'src');import version;print(version.identity_label())")
    out = subprocess.run([sys.executable, "-I", "-c", code], cwd=root, capture_output=True, text=True, check=True)
    assert FULL.match(out.stdout.strip()), out.stdout


def test_install_summary_is_per_root_not_cached_across_roots(tmp_path):
    a = _install(tmp_path / "a" if (tmp_path / "a").mkdir() is None else tmp_path / "a", sha="1" * 40)
    b = _install(tmp_path / "b" if (tmp_path / "b").mkdir() is None else tmp_path / "b", sha="2" * 40)
    fa, fb = install_summary.facts(a), install_summary.facts(b)
    assert fa["commit"] == "1" * 12 and fb["commit"] == "2" * 12
    assert fa["name"] != fb["name"] and fa["commit_date"] == fb["commit_date"] == "2026-11-28 1950"
    assert "version" not in sys.modules or Path(sys.modules["version"].__file__).parent != a / "src"


def test_install_summary_reports_name_and_date_for_this_checkout():
    f = install_summary.facts(ROOT)
    assert f["name"] != install_summary.UNKNOWN and f["commit_date"] != install_summary.UNKNOWN


def test_web_pages_carry_the_full_identity_and_no_placeholder():
    import portal
    import version
    label = version.identity_label()
    page = portal._page().decode()
    assert label in page and "__SC_VERSION__" not in page
    if version.RUNNING_REVISION:
        assert FULL.match(label), label


def test_gtk_header_badge_never_truncates_the_date_and_name():
    source = (ROOT / "src" / "panel_ui.py").read_text()
    block = source[source.index("identity_badge = Gtk.Label"):source.index("self.version_badge")]
    assert "identity_label()" in block and "set_wrap(True)" in block
    assert "set_ellipsize" not in block, "ellipsis cuts the trailing date and two-word name"
    assert "set_tooltip_text(version.identity_label())" in block


def test_running_build_identity_is_complete_when_revision_is_known():
    import version
    if version.RUNNING_REVISION is None:
        pytest.skip("no readable revision in this environment")
    assert FULL.match(version.identity_label()), version.identity_label()
