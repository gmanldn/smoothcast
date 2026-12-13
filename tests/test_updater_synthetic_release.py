"""Real managed_fetch.fetch_stage against the scripted loopback release service (#6965).

Only the network boundary is mocked: the opener maps the official URLs onto a loopback
SyntheticReleaseServer. Staging, archive unpacking and stage verification are production code.
"""
import io
import sys
import tarfile
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import managed_fetch as mf  # noqa: E402
from synthetic_release_server import SyntheticReleaseServer  # noqa: E402

TIP = "c" * 40


def _archive(tip: str) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in (("src/version.py", b'__version__ = "2.8.1"\n'), ("README", b"x\n")):
            info = tarfile.TarInfo(f"smoothcast-{tip}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _opener(server):
    def open_(request, timeout):
        url = request.full_url
        path = url.split("api.github.com", 1)[1] if "api.github.com" in url else \
            "/archive" + url.split("/tar.gz", 1)[1]
        return urllib.request.urlopen(server.url + path, timeout=timeout)
    return open_


def _serve(server, *, corrupt=False, first=None):
    commit = {"sha": TIP, "commit": {"committer": {"date": "2026-12-13T00:00:00Z"}}}
    server.script(f"/repos/gmanldn/smoothcast/commits/{TIP}", [*( [first] if first else []), commit])
    server.artifact(f"/archive/{TIP}", _archive(TIP), corrupt=corrupt)


def test_rate_limited_then_served_candidate_stages_and_verifies(tmp_path):
    with SyntheticReleaseServer() as srv:
        _serve(srv, first=srv.fault(429, retry_after=1))
        with pytest.raises(mf.RateLimitError):
            mf.fetch_stage(tmp_path, TIP, opener=_opener(srv))
        assert not (tmp_path / TIP[:12]).exists()
        stage = mf.fetch_stage(tmp_path, TIP, opener=_opener(srv))
    mf.verify_stage(stage, TIP)
    assert (stage / "src" / "version.py").is_file()


def test_corrupt_archive_is_refused_and_leaves_no_stage_or_scratch(tmp_path):
    with SyntheticReleaseServer() as srv:
        _serve(srv, corrupt=True)
        with pytest.raises(mf.FetchError):
            mf.fetch_stage(tmp_path, TIP, opener=_opener(srv))
    assert list(tmp_path.iterdir()) == []


def test_answer_for_a_different_commit_is_refused(tmp_path):
    with SyntheticReleaseServer() as srv:
        srv.script(f"/repos/gmanldn/smoothcast/commits/{TIP}", [{"sha": "d" * 40}])
        with pytest.raises(mf.FetchError):
            mf.fetch_stage(tmp_path, TIP, opener=_opener(srv))
        assert srv.requests == [("GET", f"/repos/gmanldn/smoothcast/commits/{TIP}")]
