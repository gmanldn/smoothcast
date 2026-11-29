import doctor
import media_tools


def test_doctor_checks_the_shipped_sidecar_not_path_when_frozen(tmp_path, monkeypatch):
    root = tmp_path / "Smooth Cast ünï"
    (root / "ffmpeg").mkdir(parents=True)
    monkeypatch.setattr(media_tools, "_strict", lambda: True)
    monkeypatch.setattr(media_tools, "_install_root", lambda: root)
    hostile = []
    monkeypatch.setattr(media_tools.shutil, "which", lambda n: hostile.append(n) or "C:/evil/ffmpeg.exe")
    result = doctor.ffmpeg(filters=lambda: set(doctor.REQUIRED_FILTERS))
    assert result.status == doctor.FAIL and "ffmpeg" in result.detail   # sidecar absent: no ambient fallback
    assert hostile == []                                                # PATH never consulted
    for name in ("ffmpeg", "ffprobe"):
        (root / "ffmpeg" / f"{name}.exe").write_bytes(b"MZ")
    result = doctor.ffmpeg(filters=lambda: set(doctor.REQUIRED_FILTERS))
    assert result.status == doctor.PASS and hostile == []


def test_doctor_in_source_mode_still_uses_path(monkeypatch):
    monkeypatch.setattr(media_tools, "_strict", lambda: False)
    monkeypatch.setattr(media_tools.shutil, "which", lambda n: "/usr/bin/" + n)
    assert doctor.ffmpeg(filters=lambda: set(doctor.REQUIRED_FILTERS)).status == doctor.PASS
