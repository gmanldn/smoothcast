import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import doctor


def test_python_ffmpeg_and_filters():
    assert doctor.python_version((3, 9, 1)).status == "fail"
    assert doctor.python_version((3, 12, 0)).status == "pass"
    assert doctor.ffmpeg(lambda t: None).status == "fail"
    assert doctor.ffmpeg(lambda t: "/x", lambda: {"subtitles"}).status == "warn"
    assert doctor.ffmpeg(lambda t: "/x", lambda: set(doctor.REQUIRED_FILTERS)).status == "pass"
    assert doctor.ffmpeg(lambda t: "/x").status == "warn"


def test_receiver_disk_tmp_listener_clock():
    def refuse(addr, timeout):
        raise ConnectionRefusedError
    assert doctor.receiver("tv", connect=refuse).status == "fail"
    ok = SimpleNamespace(close=lambda: None)
    assert doctor.receiver("tv", connect=lambda a, t: ok).status == "pass"
    assert doctor.disk_space("/", lambda p: SimpleNamespace(free=10)).status == "warn"
    assert doctor.disk_space("/", lambda p: SimpleNamespace(free=10 * 1024 ** 3)).status == "pass"
    def deny(p):
        raise OSError
    assert doctor.disk_space("/", deny).status == "fail"
    assert doctor.temp_writable().status == "pass"
    assert doctor.listener().status == "pass"
    assert doctor.clock(lambda: 5).status == "warn" and doctor.clock().status == "pass"


def test_run_survives_a_crashing_check_and_reports_json_and_exit_code():
    def boom():
        raise RuntimeError("x")
    results = doctor.run([doctor.clock, boom])
    assert results[1].status == "fail" and "RuntimeError" in results[1].detail
    data = json.loads(doctor.to_json(results))
    assert data["status"] == "fail" and len(data["checks"]) == 2
    assert doctor.exit_code(results) == 2 and doctor.exit_code(results[:1]) == 0


def test_vpn_route_warns_only_for_tunnel_interfaces():
    import doctor_vpn

    assert doctor_vpn.vpn_route("wg0").status == doctor_vpn.WARN
    assert "LAN" in doctor_vpn.vpn_route("tun0").fix
    assert doctor_vpn.vpn_route("eth0").status == doctor_vpn.PASS
    assert doctor_vpn.vpn_route(None).status == doctor_vpn.PASS


def test_probe_filters_parses_ffmpeg_listing_and_fails_soft():
    listing = ("Filters:\n  T.. = Timeline support\n ... acompressor      A->A       Audio compressor.\n"
               " T.C subtitles        V->V       Render text subtitles onto input video.\n"
               " .S. overlay          VV->V      Overlay a video source.\n")

    def run(cmd, **kw):
        assert cmd[0] == "/x" and "-filters" in cmd and kw["timeout"] <= 5
        return SimpleNamespace(returncode=0, stdout=listing)
    assert doctor.probe_filters(run, lambda t: "/x") == {"acompressor", "subtitles", "overlay"}
    listing = listing.replace(" ... a", " .. a").replace(" T.C s", " T. s").replace(" .S. o", " .S o")  # FFmpeg 8
    assert doctor.probe_filters(run, lambda t: "/x") == {"acompressor", "subtitles", "overlay"}
    assert doctor.probe_filters(run, lambda t: None) is None
    assert doctor.probe_filters(lambda *a, **k: SimpleNamespace(returncode=1, stdout=""), lambda t: "/x") is None

    def boom(*a, **k):
        raise OSError
    assert doctor.probe_filters(boom, lambda t: "/x") is None


def test_doctor_main_checks_filters_for_real(monkeypatch, capsys):
    monkeypatch.setattr(doctor, "probe_filters", lambda: set(doctor.REQUIRED_FILTERS))
    monkeypatch.setattr(doctor.media_tools, "find_media_tool", lambda name: "/x")
    names = []
    real_run = doctor.run
    monkeypatch.setattr(doctor, "run", lambda checks: names.extend(c() for c in checks[:2]) or real_run([]))
    doctor.main(["--json"])
    assert [r.status for r in names] == ["pass", "pass"] and "all required filters" in names[1].detail


def test_printed_details_are_masked_like_the_diagnostics_bundle(monkeypatch, capsys):
    """#211: people paste this output into bug reports."""
    import diagnostics

    home = Path.home() / "Films"
    details = ["Network route found via 192.168.1.20", "Cannot reach 10.0.0.7:8009 (TimeoutError)",
               f"Storage folder ok: {home}", "Storage folder ok: /srv/media/alice/films",
               "Network route found via fe80::1ff:fe23:4567:890a"]
    monkeypatch.setattr(doctor, "run", lambda checks: [
        doctor.Result("check", doctor.PASS, detail) for detail in details])
    for argv in ([], ["--json"]):
        assert doctor.main(argv) == 0
        out = capsys.readouterr().out
        for secret in ("192.168.1.20", "10.0.0.7", str(Path.home()), "/srv/media", "alice", "fe80"):
            assert secret not in out, (argv, secret)
        for detail in details:
            shown = diagnostics.redact(detail, home=str(Path.home()))
            assert (json.dumps(shown) if argv else shown) in out  # JSON doubles a Windows path's backslashes


@pytest.mark.parametrize("nested", [True, False])
def test_the_real_home_folder_is_masked_when_home_points_elsewhere(monkeypatch, tmp_path, capsys, nested):
    """#10330: in a sandbox the bare real path used to shorten to the account name."""
    import paths

    real = tmp_path / "zebedee"
    sandbox = real / "sandbox-box" if nested else tmp_path / "sandbox-box"
    monkeypatch.setattr(paths, "account_home", lambda: real)
    monkeypatch.setattr(paths, "home", lambda: sandbox)
    monkeypatch.setattr(doctor, "run", lambda checks: [
        doctor.Result("check", doctor.PASS, f"Storage folder ok: {folder}")
        for folder in (real, real / "My Films", sandbox, sandbox / "Films")])
    for argv in ([], ["--json"]):
        assert doctor.main(argv) == 0
        out = capsys.readouterr().out
        assert "zebedee" not in out and "sandbox-box" not in out, out


@pytest.mark.skipif(sys.platform == "win32", reason="Windows has no account database module")
def test_account_home_ignores_home_and_never_returns_the_root(monkeypatch, tmp_path):
    import pwd

    import paths

    monkeypatch.setenv("HOME", str(tmp_path))
    for folder, expected in (("/home/zebedee", Path("/home/zebedee")), ("/", None), ("", None)):
        monkeypatch.setattr(pwd, "getpwuid", lambda uid, folder=folder: SimpleNamespace(pw_dir=folder))
        assert paths.account_home() == expected

    def missing(uid):
        raise KeyError(uid)
    monkeypatch.setattr(pwd, "getpwuid", missing)
    assert paths.account_home() is None
