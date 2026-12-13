"""The CLI shim survives a renamed install root (#7332). Real sh, temporary HOME."""
import subprocess
import sys
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import install_cli_shim as shim  # noqa: E402


def run(home, *args):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin"}
    return subprocess.run([str(home / ".local/bin/smoothcast"), *args], env=env, text=True, capture_output=True)


def make_root(path, label):
    path.mkdir(parents=True)
    (path / "sc.py").write_text(f"import sys\nprint('{label}', *sys.argv[1:])\n")


def test_resolves_canonical_then_legacy_root_and_forwards_arguments(tmp_path):
    assert shim.install(tmp_path) == "written"
    make_root(tmp_path / ".local/opt/SmoothCast", "legacy")
    assert run(tmp_path, "--version").stdout.strip() == "legacy --version"
    make_root(tmp_path / ".local/opt/smoothcast", "canonical")
    assert run(tmp_path, "--version").stdout.strip() == "canonical --version"


def test_registered_location_wins(tmp_path):
    shim.install(tmp_path)
    make_root(tmp_path / ".local/opt/smoothcast", "canonical")
    make_root(tmp_path / "custom", "custom")
    pointer = tmp_path / ".config/smoothcast/install-location"
    pointer.parent.mkdir(parents=True)
    pointer.write_text(f"{tmp_path / 'custom'}\n")
    assert run(tmp_path).stdout.strip() == "custom"


def test_missing_install_fails_clearly(tmp_path):
    shim.install(tmp_path)
    result = run(tmp_path)
    assert result.returncode == 127 and "no installed launcher found" in result.stderr


def test_repairs_the_old_fixed_path_shim_but_not_a_foreign_file(tmp_path):
    target = tmp_path / ".local/bin/smoothcast"
    target.parent.mkdir(parents=True)
    target.write_text('#!/bin/sh\nexec "/home/x/.local/opt/SmoothCast/sc.py" "$@"\n')
    assert shim.install(tmp_path) == "written" and shim.install(tmp_path) == "unchanged"
    target.write_text("#!/bin/sh\necho mine\n")
    assert shim.install(tmp_path) == "foreign_file_left_alone"
    assert target.read_text().endswith("echo mine\n")
    assert shim.install(tmp_path, force=True) == "written"


def test_symlink_is_never_replaced(tmp_path):
    target = tmp_path / ".local/bin/smoothcast"
    target.parent.mkdir(parents=True)
    target.symlink_to(tmp_path / "elsewhere")
    assert shim.install(tmp_path) == "symlink_left_alone" and target.is_symlink()
