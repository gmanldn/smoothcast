"""The packaged-cast check really casts, and fails when the cast helper is missing (#10484)."""
from pathlib import Path
import shutil
import sys
import tarfile

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "ci"))
import packaged_cast

pytestmark = pytest.mark.integration
needs_tools = pytest.mark.skipif(sys.platform == "win32" or not shutil.which("ffmpeg"), reason="needs POSIX and FFmpeg")


def program(folder: Path, extra: str = "") -> Path:
    """A stand-in for the packaged program: the source service behind the same command."""
    path = folder / "SmoothCast"
    path.write_text(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(ROOT / 'src')!r})\n{extra}\n"
                    "import cli\nraise SystemExit(cli.main())\n", encoding="utf-8")
    path.chmod(0o755)
    return path


@needs_tools
def test_the_check_plays_a_film_to_the_fake_receiver(tmp_path):
    assert ".m3u8" in packaged_cast.cast(program(tmp_path))


@needs_tools
def test_a_missing_cast_helper_fails_the_check(tmp_path, monkeypatch):
    monkeypatch.setattr(packaged_cast, "CAST_WAIT", 20.0)
    broken = ("import frozen_runtime\n"
              "frozen_runtime.cast_helper_command = lambda script, args: [sys.executable, '/missing.py', *args]")
    with pytest.raises(packaged_cast.CastFailed, match="never offered the film"):
        packaged_cast.cast(program(tmp_path, broken))


def test_only_a_macos_app_is_started_with_finders_path():
    env = {"PATH": "/opt/homebrew/bin:/usr/bin", "HOME": "/x"}
    app = Path("/w/SmoothCast.app/Contents/MacOS/SmoothCast")
    assert packaged_cast.start_env(app, env) == {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "HOME": "/x"}
    assert packaged_cast.start_env(Path("/usr/lib/smoothcast/SmoothCast"), env) == env


def test_archives_are_unpacked_and_an_empty_one_is_refused(tmp_path, capsys):
    (tmp_path / "SmoothCast").mkdir()
    (tmp_path / "SmoothCast" / "SmoothCast").write_bytes(b"x")
    archive, empty = tmp_path / "a.tar.gz", tmp_path / "b.tar.gz"
    with tarfile.open(archive, "w:gz") as handle:
        handle.add(tmp_path / "SmoothCast", arcname="SmoothCast")
    with tarfile.open(empty, "w:gz"):
        pass
    assert packaged_cast.executable(archive, tmp_path / "out").read_bytes() == b"x"
    assert packaged_cast.main([str(empty)]) == 1
    assert "no SmoothCast program" in capsys.readouterr().err


@pytest.mark.parametrize("job, archive", [("linux", "smoothcast-linux.tar.gz"), ("macos", "smoothcast-darwin.tar.gz")])
def test_each_archive_must_cast_before_it_is_uploaded(job, archive):
    steps = yaml.safe_load((ROOT / ".github/workflows/package.yml").read_text(encoding="utf-8"))["jobs"][job]["steps"]
    index = next(i for i, step in enumerate(steps) if f"packaged_cast.py dist/{archive}" in step.get("run", ""))
    run = steps[index]["run"]
    assert run.index("archive_frozen_artifact.py") < run.index("packaged_cast.py")
    assert "if" not in steps[index] and "continue-on-error" not in steps[index]
    assert index < next(i for i, step in enumerate(steps) if "upload-artifact" in step.get("uses", ""))
