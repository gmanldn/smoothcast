"""No network or real receiver access: isolated Git transport contract."""
from pathlib import Path
from types import SimpleNamespace
import io
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import installer_git as ig
import managed_fetch as mf

TIP = "a" * 40
OLD = "b" * 40


@pytest.mark.parametrize("ancestor", [True, False])
def test_git_fallback_pins_official_ref_and_proves_ancestry(tmp_path, monkeypatch, ancestor):
    monkeypatch.setattr(ig.shutil, "which", lambda _: "/fake/git")
    monkeypatch.setenv("GIT_SSL_NO_VERIFY", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_DIR", "/untrusted")
    calls = []
    def run(cmd, **kwargs):
        calls.append(cmd)
        assert kwargs["cwd"].parent == tmp_path
        assert kwargs["env"]["GIT_ALLOW_PROTOCOL"] == "https"
        assert kwargs["env"]["GIT_CONFIG_GLOBAL"] == ig.os.devnull
        assert "GIT_SSL_NO_VERIFY" not in kwargs["env"]
        assert "GIT_CONFIG_COUNT" not in kwargs["env"]
        assert "GIT_DIR" not in kwargs["env"]
        assert "http.sslVerify=true" in cmd
        assert "http.followRedirects=false" in cmd
        if "rev-parse" in cmd:
            return SimpleNamespace(returncode=0, stdout=TIP.encode())
        if "merge-base" in cmd:
            found = ancestor and sum("fetch" in c for c in calls) >= 2
            return SimpleNamespace(returncode=0 if found else 1, stdout=b"")
        if "show" in cmd:
            return SimpleNamespace(returncode=0, stdout=b"1893456000")
        if "archive" in cmd:
            path = next(a.split("=", 1)[1] for a in cmd if a.startswith("--output="))
            with tarfile.open(path, "w:gz") as tar:
                for name, body in (("src/version.py", b"MAJOR = 2"), ("sc.py", b"pass")):
                    info = tarfile.TarInfo(f"smoothcast-{TIP}/{name}")
                    info.size = len(body)
                    tar.addfile(info, io.BytesIO(body))
        return SimpleNamespace(returncode=0, stdout=b"")
    monkeypatch.setattr(ig.subprocess, "run", run)
    if ancestor:
        stage, tip = ig.acquire(tmp_path, OLD, report=lambda _: None)
        assert tip == TIP and (stage / mf.MARKER).read_text().splitlines()[0] == TIP
        assert b"\r" not in (stage / mf.MARKER).read_bytes()
        assert (stage / "sc.py").is_file()
    else:
        with pytest.raises(mf.FetchError, match="not a proven ancestor"):
            ig.acquire(tmp_path, OLD, report=lambda _: None)
        assert not any("archive" in c for c in calls)
    fetches = [c for c in calls if "fetch" in c]
    assert ig.REMOTE in fetches[0] and fetches[0][-1] == "+" + ig.REF + ":" + ig.REF
    assert all(c[-1] == TIP for c in fetches[1:])
    assert not any(p.name.startswith(".git-install-") for p in tmp_path.iterdir())


def test_missing_git_is_actionable(tmp_path, monkeypatch):
    monkeypatch.setattr(ig.shutil, "which", lambda _: None)
    with pytest.raises(mf.FetchError, match="Git is not installed"):
        ig.acquire(tmp_path, None)
