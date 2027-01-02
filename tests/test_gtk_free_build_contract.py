"""Build, bootstrap and CI never provision or require GTK (#3799, #3806, #3813, #961).

Static only: nothing here builds a package. The only GTK strings allowed in the
guarded files are guards that prove GTK is ABSENT, plus the read-only historical
probe in setup/managed_probe.py. packaging/flatpak is owned by its own lane.
"""
from __future__ import annotations

import re
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))

PROVISIONING = re.compile(
    r"gir1\.2-|python3-gi|pygobject|libadwaita|gobject-introspection|gtk3|gtk4|gtk\+|"
    r"mingw-w64-\S*-gtk|install_gtk_import_deps|SELFHOSTED_GTK|--system-site-packages|"
    r"from gi\.repository|require_version", re.IGNORECASE)
# (file, exact substring) pairs that are guards proving GTK is absent, or the
# Windows UCRT64 ABI-matched venv (psutil/zeroconf/PyInstaller), not GTK.
ALLOWED = {
    (".github/workflows/develop-regressions.yml", "PyGObject must be absent"),
    (".github/workflows/develop-regressions.yml", "has no PyGObject"),
    (".github/workflows/verify.yml", "- name: Verify the portable interpreter has no PyGObject"),
    (".github/workflows/verify.yml", 'run: python -c "import importlib.util; import sys; '
     "sys.exit('PyGObject must be absent from the portable regression lane' "
     "if importlib.util.find_spec('gi') else 0)" + '"'),
    (".github/workflows/package.yml", "python -m venv --system-site-packages .packaging-venv"),
    (".github/workflows/packaged-youtube-windows.yml", "python -m venv --system-site-packages .packaging-venv"),
}
GUARDED = ("packaging/SmoothCast.spec", "packaging/windows/Product.wxs",
           "scripts/build_release.py", "scripts/build_windows_msi.py",
           "scripts/ci/verify_frozen_artifact.py", "scripts/ci/verify_installed_artifact.py",
           "scripts/ci/smoke_windows_msi.py", "scripts/ci/windows_payload.py",
           "pyproject.toml")


def _guarded_files():
    files = [ROOT / name for name in GUARDED]
    files += sorted((ROOT / ".github" / "workflows").glob("*.yml"))
    files = [f for f in files if f.name != "flatpak.yml"]
    return files


def test_no_gtk_provisioning_in_build_specs_scripts_or_workflows():
    problems = []
    for path in _guarded_files():
        rel = path.relative_to(ROOT).as_posix()
        for number, line in enumerate(path.read_text("utf-8").splitlines(), 1):
            if PROVISIONING.search(line) and not any(
                    rel == name and snippet in line for name, snippet in ALLOWED):
                problems.append(f"{rel}:{number}: {line.strip()[:100]}")
    assert not problems, problems


def test_no_gtk_extra_or_description():
    text = (ROOT / "pyproject.toml").read_text("utf-8")
    assert not re.search(r"(?m)^gtk\s*=", text)
    assert "gtk" not in re.search(r'(?m)^description = .*$', text).group(0).lower()


def test_frozen_spec_excludes_gi_and_keeps_mpris():
    spec = (ROOT / "packaging" / "SmoothCast.spec").read_text("utf-8")
    assert 'excludes=["gi"]' in spec
    hidden = spec.split("hiddenimports=[", 1)[1].split("    ],", 1)[0]
    assert not re.search(r"\bgi\b|gtk|adw|gobject|cast_portal", hidden, re.IGNORECASE)
    assert 'collect_submodules("dbus_fast") if sys.platform == "linux"' in hidden


def test_deleted_gtk_build_helpers_stay_deleted():
    for name in ("scripts/ci/install_gtk_import_deps.py", "scripts/ci/fix_macos_pillow_harfbuzz.py",
                 "docs/CI_GTK_BOOTSTRAP.md"):
        assert not (ROOT / name).exists(), name


def test_bootstrap_never_provisions_gtk(monkeypatch):
    import bootstrap
    monkeypatch.setenv("SMOOTHCAST_REQUIRE_GTK", "1")
    env = {"SMOOTHCAST_REQUIRE_GTK": "1"}
    packages = list(bootstrap.windows_packages(env)) + list(bootstrap.macos_packages(env))
    for manager in bootstrap.LINUX_CORE_PACKAGES:
        packages += bootstrap.linux_packages(manager)
    assert packages
    assert not [p for p in packages if re.search(r"gtk|adw|gobject|\bgi\b|pygobject", p, re.I)]
    assert not hasattr(bootstrap, "gtk_required") and not hasattr(bootstrap, "gui_ok")
    assert bootstrap.venv_site_flags(env) == []
    assert not any(re.search(r"gtk|pygobject", p, re.I) for p in bootstrap.PIP_PACKAGES)


def test_preflight_does_not_import_gi():
    for name in ("scripts/build_release.py", "scripts/ci/verify_frozen_artifact.py",
                 "scripts/ci/verify_installed_artifact.py"):
        text = (ROOT / name).read_text("utf-8")
        assert not re.search(r"^\s*(import gi\b|from gi\b)", text, re.MULTILINE), name
        assert "gi.require_version" not in text, name


def test_gtk_absence_guards_remain():
    regressions = (ROOT / ".github/workflows/develop-regressions.yml").read_text("utf-8")
    assert "PyGObject must be absent" in regressions
    verify = (ROOT / ".github/workflows/verify.yml").read_text("utf-8")
    native = verify.split("\n  candidate-native:\n", 1)[1].split("\n  browser-shards:", 1)[0]
    assert "sys.exit('PyGObject must be absent from the portable regression lane' " \
           "if importlib.util.find_spec('gi') else 0)" in native
    assert "find_spec('gi') is None" in (ROOT / ".github/workflows/headless-acceptance.yml").read_text("utf-8")
    assert 'assert "gi" not in sys.modules' in (
        ROOT / "scripts/ci/verify_installed_artifact.py").read_text("utf-8")
