"""An installed copy stages the pinned HTTPS archive: no git, no checkout (#1695)."""
from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
import auto_update as A  # noqa: E402
import managed_fetch as mf  # noqa: E402

TIP = "a" * 40
OLD = "b" * 40
VERSION = b"MAJOR = 2\nMINOR = 5\nPATCH = 9\n"


def make_archive(sha=TIP, extra=()):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in (("src/version.py", VERSION), ("sc.py", b"print('hi')\n"), *extra):
            info = tarfile.TarInfo(f"smoothcast-{sha}/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class Net:
    """Stand-in for urlopen: serves GitHub-shaped answers and records the URLs asked for."""

    def __init__(self, archive=None, reason="valid", sha=TIP, status="ahead"):
        self.urls, self.archive = [], make_archive() if archive is None else archive
        self.reason, self.sha, self.status = reason, sha, status

    def __call__(self, request, timeout=0):
        url = request.full_url
        self.urls.append(url)
        if url.startswith("https://codeload.github.com/"):
            body = self.archive
        elif "/compare/" in url:
            body = json.dumps({"status": self.status}).encode()
        else:
            body = json.dumps({"sha": self.sha, "commit": {
                "committer": {"date": "2026-12-03T10:20:30Z"},
                "verification": {"reason": self.reason}}}).encode()
        return io.BytesIO(body)


def no_git(*_a, **_k):
    raise FileNotFoundError("git")


def test_stage_is_unpacked_from_the_pinned_archive_with_the_build_marker(tmp_path):
    net = Net()
    stage = mf.fetch_stage(tmp_path, TIP, net)
    assert stage == tmp_path / TIP[:12] and (stage / "sc.py").is_file()
    assert (stage / "src" / ".smoothcast-build").read_text() == f"{TIP}\n2026-12-03 102030\n"
    assert not (stage / ".git").exists()
    assert f"https://codeload.github.com/gmanldn/smoothcast/tar.gz/{TIP}" in net.urls
    import version
    import commit_identity
    assert version.read_checkout_revision(stage) == TIP
    assert commit_identity.read_checkout_commit_date(stage, TIP) == "2026-12-03 102030"
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".")]  # scratch cleaned


def test_a_reused_stage_is_verified_not_redownloaded(tmp_path):
    mf.fetch_stage(tmp_path, TIP, Net())
    net = Net()
    mf.fetch_stage(tmp_path, TIP, net)
    assert net.urls == []
    (tmp_path / TIP[:12] / "src" / ".smoothcast-build").write_text(f"{OLD}\n2026-12-03 102030\n")
    with pytest.raises(mf.FetchError):
        mf.fetch_stage(tmp_path, TIP, Net())


def test_refusals_leave_nothing_staged(tmp_path):
    for net in (Net(reason="invalid"), Net(sha=OLD),
                Net(archive=make_archive(extra=[("../../escape.py", b"x")]))):
        with pytest.raises(mf.FetchError):
            mf.fetch_stage(tmp_path, TIP, net)
    with pytest.raises(mf.FetchError):
        mf.fetch_stage(tmp_path, "main", Net())
    assert list(tmp_path.iterdir()) == []


def test_only_https_official_hosts_are_contacted():
    with pytest.raises(mf.FetchError):
        mf._open("http://api.github.com/x", Net(), "x", 1)
    with pytest.raises(mf.FetchError):
        mf._open("https://evil.example/x", Net(), "x", 1)


def test_oversized_archives_are_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(mf, "MAX_BYTES", 100)
    with pytest.raises(mf.FetchError, match="larger"):
        mf.fetch_stage(tmp_path, TIP, Net())
    assert list(tmp_path.iterdir()) == []


def test_tip_and_forward_ancestry_come_from_github():
    assert mf.latest_tip(Net()) == TIP
    assert mf.latest_tip(Net(sha="nope")) is None
    assert mf.is_forward(OLD, TIP, Net(status="ahead")) and mf.is_forward(TIP, TIP, Net(status="identical"))
    assert not mf.is_forward(OLD, TIP, Net(status="behind")) and not mf.is_forward(OLD, TIP, Net(status="diverged"))
    assert mf.is_forward(None, TIP, Net(status="behind")) and not mf.is_forward("junk", TIP, Net())


def test_installed_updater_works_with_no_git_and_no_checkout(tmp_path, monkeypatch):
    """Tip, stage and forward re-validation succeed with git absent from the machine."""
    net = Net()
    monkeypatch.setattr(mf, "default_open", net)
    assert A.latest_tip(run=no_git) == TIP
    monkeypatch.setattr(A.subprocess, "run", no_git)
    stage = A.stage_installed(tmp_path, TIP)
    assert (stage / "sc.py").is_file()
    assert A.validate_staged(stage, TIP, OLD)
    net.status = "behind"
    assert not A.validate_staged(stage, TIP, OLD)


def test_newest_green_commit_is_chosen_without_git(tmp_path, monkeypatch):
    mid = "c" * 40
    history = [TIP, mid, OLD]

    def fake(request, timeout=0):
        url = request.full_url
        if "/commits?sha=develop" in url:
            return io.BytesIO(json.dumps([{"sha": s} for s in history]).encode())
        return io.BytesIO(json.dumps({"status": "ahead"}).encode())

    monkeypatch.setattr(mf, "default_open", fake)
    monkeypatch.setattr(A, "_sync_cache", no_git)
    got = A.latest_qualified_tip(tmp_path, OLD, tip_fn=lambda: TIP,
                                 verdict_fn=lambda sha: sha == mid,
                                 fetch=lambda url: {"workflow_runs": [
                                     {"head_sha": mid, "status": "completed", "conclusion": "success"}]})
    assert got == mid
    monkeypatch.setattr(mf, "default_open", lambda *a, **k: (_ for _ in ()).throw(OSError("offline")))
    assert A.latest_qualified_tip(tmp_path, OLD, tip_fn=lambda: TIP, verdict_fn=lambda s: False,
                                  fetch=lambda url: {"workflow_runs": [
                                      {"head_sha": mid, "status": "completed", "conclusion": "success"}]}) == TIP


def test_unchanged_answers_are_revalidated_with_etag_not_refetched():
    import urllib.error
    mf._CACHE.clear()
    seen = []

    class Reply(io.BytesIO):
        headers = {"ETag": '"abc"'}

    def fake(request, timeout=0):
        seen.append(request.get_header("If-none-match"))
        if request.get_header("If-none-match"):
            raise urllib.error.HTTPError(request.full_url, 304, "Not Modified", {}, None)
        return Reply(json.dumps({"sha": TIP}).encode())

    assert mf.latest_tip(fake) == TIP
    assert mf.latest_tip(fake) == TIP
    assert seen == [None, '"abc"']
    mf._CACHE.clear()


def test_etag_cache_evicts_oldest_instead_of_freezing_when_full(monkeypatch):
    class Resp:
        headers = {"ETag": '"e"'}
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self, n=-1): return b"{}"
    monkeypatch.setattr(mf, "_CACHE_MAX", 2)
    mf._CACHE.clear()
    for name in ("a", "b", "c"):
        mf._json(f"https://api.github.com/{name}", lambda req, timeout: Resp())
    assert list(mf._CACHE) == ["https://api.github.com/b", "https://api.github.com/c"]
    mf._CACHE.clear()


def test_truncated_http_answer_is_offline_not_a_crash():
    import http.client

    class Cut:
        def read(self, *_a):
            raise http.client.IncompleteRead(b"{")

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    assert mf.latest_tip(lambda *_a, **_k: Cut()) is None
    assert mf.is_forward("c" * 40, TIP, lambda *_a, **_k: Cut()) is False


def test_corrupt_stage_marker_is_a_fetch_error(tmp_path):
    final = tmp_path / TIP[:12]
    (final / "src").mkdir(parents=True)
    (final / mf.MARKER).write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(mf.FetchError):
        mf.verify_stage(final, TIP)


def test_official_url_rejects_other_hosts_userinfo_and_schemes():
    assert mf.official_url("https://api.github.com/repos/x")
    assert mf.official_url("https://codeload.github.com/o/r/tar.gz/abc")
    for bad in ("http://api.github.com/x", "https://evil.example/x", "https://api.github.com@evil.example/x",
                "https://evil.example#@api.github.com/", "https://evil.example?@api.github.com/",
                "https://api.github.com.evil.example/x", "https://127.0.0.1/x",
                "https://169.254.169.254/latest/meta-data", "file:///etc/passwd", None, 5):
        assert not mf.official_url(bad), bad


def test_redirect_hops_stay_on_official_hosts():
    import urllib.error
    import urllib.request
    handler = mf._OfficialRedirects()
    request = urllib.request.Request("https://api.github.com/repos/o/r/tarball/abc")
    ok = handler.redirect_request(request, None, 302, "Found", {}, "https://codeload.github.com/o/r/tar.gz/abc")
    assert ok is not None and ok.full_url == "https://codeload.github.com/o/r/tar.gz/abc"
    for bad in ("http://codeload.github.com/x", "https://evil.example/x", "https://169.254.169.254/",
                "https://[::1]/", "https://codeload.github.com@evil.example/"):
        with pytest.raises(urllib.error.URLError):
            handler.redirect_request(request, None, 302, "Found", {}, bad)


def test_default_opener_installs_the_redirect_guard():
    assert any(isinstance(h, mf._OfficialRedirects) for h in mf._OPENER.handlers)


def test_verdict_payload_refuses_non_official_hosts():
    with pytest.raises(ValueError):
        A._verdict_payload("https://evil.example/repos/x/actions/runs")


def test_is_forward_accepts_a_compare_answer_over_a_mebibyte(tmp_path):
    """#2985: an install hundreds of commits behind gets a >1 MiB compare answer."""
    seen = []

    def big(request, timeout=0):
        seen.append(request.full_url)
        return io.BytesIO(json.dumps({"status": "ahead", "files": ["x" * 100] * 20000}).encode())

    assert mf.MAX_JSON < len(json.dumps({"files": ["x" * 100] * 20000}))
    assert mf.is_forward(OLD, TIP, big) is True
    assert "per_page=1" in seen[0]


def test_is_forward_still_fails_closed_on_an_absurd_compare_answer():
    huge = io.BytesIO(b'{"status":"ahead","pad":"' + b"x" * (mf.MAX_COMPARE_JSON + 10) + b'"}')
    assert mf.is_forward(OLD, TIP, lambda *_a, **_k: huge) is False


def test_other_api_answers_keep_the_one_mebibyte_cap():
    huge = io.BytesIO(b'{"sha":"' + b"x" * (mf.MAX_JSON + 10) + b'"}')
    assert mf.latest_tip(lambda *_a, **_k: huge) is None


def test_archive_staging_prunes_old_stages(tmp_path, monkeypatch):
    import os
    for index in range(5):
        old = tmp_path / f"{index:012d}"
        old.mkdir()
        os.utime(old, (1000 + index, 1000 + index))
    monkeypatch.setattr(mf, "fetch_stage", lambda root, tip: (Path(root) / tip[:12]).mkdir() or Path(root) / tip[:12])
    stage = A.stage_installed(tmp_path, TIP)
    names = sorted(p.name for p in tmp_path.iterdir() if p.is_dir())
    assert stage.name in names and len(names) == A.KEEP_STAGED
