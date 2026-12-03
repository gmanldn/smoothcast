import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
README = ROOT / "setup" / "README.md"


def _section() -> str:
    text = README.read_text(encoding="utf-8")
    start = text.index("## Install-state database: route inventory (#821)")
    return text[start:text.index("\n## ", start + 1)]


def test_route_inventory_names_every_install_route_and_stays_unverified():
    body = " ".join(_section().split())
    for needed in ("linuxsetup.sh", "macsetup.sh", "winsetup.bat", "managed_activation.py",
                   "SmoothCast.spec", "DMG", "MSI", "Flatpak", "UNVERIFIED",
                   "never by a privileged installer"):
        assert needed in body, needed


def test_inventory_references_exist():
    body = _section()
    for rel in ("src/install_store.py", "setup/managed_activation.py", "packaging/SmoothCast.spec",
                "setup/linuxsetup.sh", "setup/macsetup.sh", "setup/winsetup.bat"):
        assert rel.rsplit("/", 1)[-1] in body
        assert (ROOT / rel).is_file(), rel
    for name in ("record_successful_activation", "clear_activity", "initialize"):
        assert f"def {name}" in (ROOT / "src" / "install_store.py").read_text(encoding="utf-8")
    assert "_initialize_install_store" in (ROOT / "src" / "cast_control.py").read_text(encoding="utf-8")
