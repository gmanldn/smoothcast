"""Hostile or malformed input to setup/shortcuts, fresh_start and installed_update (#2368)."""
from pathlib import Path
import plistlib
import subprocess
import sys
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import fresh_start
import installed_update
import shortcuts


def _app(applications, payload):
    contents = applications / "Applications" / "SmoothCast.app" / "Contents"
    contents.mkdir(parents=True)
    (contents / "Info.plist").write_bytes(payload)
    return contents


@pytest.mark.parametrize("payload", [b"<plist><dict><key>a", b"\xff\xfe\x00", b"", b"bplist00" + b"\0" * 40])
def test_macos_malformed_existing_plist_is_refused_not_crashed(tmp_path, payload):
    contents = _app(tmp_path, payload)
    with pytest.raises(ValueError, match="unrecognized application bundle"):
        shortcuts.install_macos(home=tmp_path)
    assert (contents / "Info.plist").read_bytes() == payload


def test_macos_foreign_plist_untouched(tmp_path):
    _app(tmp_path, plistlib.dumps({"CFBundleIdentifier": "other"}))
    with pytest.raises(ValueError, match="another application"):
        shortcuts.install_macos(home=tmp_path)


@pytest.mark.parametrize("png", [b"", b"\x89PNG\r\n\x1a\n", b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR",
                                 b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR\0\0\0\x10"])
def test_windows_icon_rejects_truncated_png(tmp_path, png):
    source, destination = tmp_path / "i.png", tmp_path / "out" / "i.ico"
    source.write_bytes(png)
    with pytest.raises(ValueError):
        shortcuts.write_windows_icon(source, destination)
    assert not destination.exists()
    assert not list(destination.parent.glob("*")) if destination.parent.exists() else True


def test_windows_install_without_appdata_is_a_clear_error(monkeypatch):
    monkeypatch.delenv("APPDATA", raising=False)
    with pytest.raises(ValueError, match="APPDATA"):
        shortcuts.install_windows()
    monkeypatch.setenv("APPDATA", "  ")
    with pytest.raises(ValueError, match="APPDATA"):
        shortcuts.install_windows()


def test_ps_literal_escapes_quotes():
    assert shortcuts.ps_literal("a'; Remove-Item x; '") == "'a''; Remove-Item x; '''"


@pytest.mark.parametrize("stdout", ["", "\n", "not json", "[]", "{}", '{"stopped": 3, "files_removed": 1}',
                                    '{"stopped": [], "files_removed": "x"}',
                                    '{"stopped": [], "files_removed": 2}', "null"])
def test_reap_helpers_unreadable_report_is_runtime_error(tmp_path, stdout):
    with mock.patch.object(fresh_start.subprocess, "run", return_value=mock.Mock(stdout=stdout)):
        with pytest.raises(RuntimeError):
            fresh_start.reap_helpers(tmp_path, keep_streaming=False)


def test_reap_helpers_tolerates_noise_before_report(tmp_path):
    out = ('warning\n{"stopped": [], "files_removed": 2, '
           '"unresolved": [], "errors": [], "remaining": []}\n')
    with mock.patch.object(fresh_start.subprocess, "run", return_value=mock.Mock(stdout=out)):
        assert fresh_start.reap_helpers(tmp_path, keep_streaming=False).files_removed == 2


def test_reap_helpers_timeout_is_bounded_and_reported(tmp_path):
    boom = subprocess.TimeoutExpired("x", 1)
    with mock.patch.object(fresh_start.subprocess, "run", side_effect=boom) as run:
        with pytest.raises(RuntimeError, match="timed out"):
            fresh_start.reap_helpers(tmp_path, keep_streaming=False)
    assert run.call_args.kwargs["timeout"] > 0


def test_reset_survives_bad_cleanup_report():
    said = []
    with mock.patch.object(fresh_start, "stop_processes", return_value=[]), \
            mock.patch.object(fresh_start.subprocess, "run", return_value=mock.Mock(stdout="garbage")):
        assert fresh_start.reset([], Path("."), say=said.append) is True
    assert "cleanup failed" in said[-1]


def test_stop_processes_ignores_non_int_and_protected_pids():
    factory = mock.Mock()
    assert fresh_start.stop_processes([True, 0, 1, -5, "7", None, 1.5], process_factory=factory,
                                      sleep=lambda _s: None) == []
    factory.assert_not_called()


@pytest.mark.skipif(not Path("/proc/self/cmdline").is_file(), reason="Linux")
def test_refresh_survives_failing_running_probe(tmp_path):
    def broken():
        raise OSError("probe failed")
    assert installed_update.refresh(tmp_path, "linux", broken) == 0


@pytest.mark.skipif(not Path("/proc/self/cmdline").is_file(), reason="Linux")
def test_refresh_survives_nul_in_installed_path():
    assert installed_update.refresh("bad\0path", "linux", lambda: False) == 0
