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


@pytest.mark.skipif(sys.platform == "win32", reason="activation flock required")
def test_rolling_retirement_preserves_durable_pending_worker_generation(tmp_path):
    import managed_retire as retire

    root = tmp_path
    for sha in (TIP, OLD, "c" * 40):
        (root / "releases" / sha).mkdir(parents=True)
    active = root / "active.json"
    active.write_text(json.dumps({"current": OLD, "previous": None, "seq": 1, "runtime": None}))
    retire.pin_active_generation(root, OLD)
    active.write_text(json.dumps({"current": TIP, "previous": None, "seq": 5, "runtime": None}))
    assert OLD not in retire.retire_generations(root, keep=0, live=set())
    assert (root / "releases" / OLD).is_dir()
    assert retire.pinned_generations(root) == {OLD}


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
        self.history = None   # newest-first SHAs the commit list serves; None = derived from status

    def __call__(self, request, timeout=0):
        url = request.full_url
        self.urls.append(url)
        if url.startswith("https://codeload.github.com/"):
            body = self.archive
        elif "&page=" in url:
            page = int(url.rsplit("&page=", 1)[1])
            history = self.history if self.history is not None else (
                [TIP, "c" * 40] + ([OLD] if self.status in ("ahead", "identical") else []))
            body = json.dumps([{"sha": sha} for sha in history[(page - 1) * 100:page * 100]]).encode()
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
    assert (stage / "src" / ".smoothcast-build").read_bytes() == f"{TIP}\n2026-12-03 102030\n".encode("ascii")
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
    monkeypatch.setattr(A, "_FORWARD_PROVEN", set())
    net = Net()
    monkeypatch.setattr(mf, "default_open", net)
    assert A.latest_tip(run=no_git) == TIP
    monkeypatch.setattr(A.subprocess, "run", no_git)
    monkeypatch.setattr(A, "_sync_cache", no_git)
    stage = A.stage_installed(tmp_path, TIP)
    assert (stage / "sc.py").is_file()
    assert A.validate_staged(stage, TIP, OLD)
    # Exact commit ancestry is immutable and the positive proof is memoised (#6947).
    net.status = "behind"
    assert A.validate_staged(stage, TIP, OLD)
    # Clear that proof to test a fresh, changed GitHub history without leaking
    # the previous assertion's process-global cache into the next case (#7259).
    monkeypatch.setattr(A, "_FORWARD_PROVEN", set())
    assert not A.validate_staged(stage, TIP, OLD)


def test_newest_green_commit_is_chosen_without_git(tmp_path, monkeypatch):
    mid = "c" * 40
    history = [TIP, mid, OLD]

    def fake(request, timeout=0):
        url = request.full_url
        if "/commits?sha=develop" in url:
            return io.BytesIO(json.dumps([{"sha": s} for s in history]).encode())
        if "&page=" in url:   # ancestry walk from the candidate named in the URL
            start = history.index(url.split("sha=")[1].split("&")[0])
            return io.BytesIO(json.dumps([{"sha": s} for s in history[start:]]).encode())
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


def _history_net(count, installed_at=None):
    """A develop of ``count`` commits (newest first, TIP first); OLD sits at ``installed_at``."""
    net = Net()
    net.history = [TIP] + [f"{i:040x}" for i in range(1, count)]
    if installed_at is not None:
        net.history[installed_at] = OLD
    return net


def test_is_forward_walks_a_1400_commit_gap_in_small_bounded_pages():
    """#2985/#3003: no single large compare answer; 15 pages of <=100 commits each."""
    net = _history_net(1500, installed_at=1400)
    assert mf.is_forward(OLD, TIP, net) is True
    assert len(net.urls) == 15 and all("/compare/" not in u for u in net.urls)
    assert all("per_page=100" in u for u in net.urls)


def test_is_forward_stops_as_soon_as_the_installed_commit_is_found():
    net = _history_net(500, installed_at=3)
    assert mf.is_forward(OLD, TIP, net) is True and len(net.urls) == 1


def test_is_forward_refuses_a_commit_that_is_not_an_ancestor():
    net = _history_net(250)
    assert mf.is_forward(OLD, TIP, net) is False and len(net.urls) == 3   # history ended


def test_is_forward_gives_up_after_the_page_budget_instead_of_walking_forever():
    net = _history_net(5000)
    assert mf.is_forward(OLD, TIP, net, max_pages=4) is False and len(net.urls) == 4


def test_is_forward_gives_up_after_the_time_budget():
    ticks = iter(range(0, 1000, 20))
    net = _history_net(5000)
    assert mf.is_forward(OLD, TIP, net, budget_s=30, clock=lambda: next(ticks)) is False
    assert len(net.urls) <= 3


def test_is_forward_rejects_an_oversized_page_and_malformed_pages():
    huge = io.BytesIO(b'[{"sha":"' + b"x" * (mf.MAX_PAGE_JSON + 10) + b'"}]')
    assert mf.is_forward(OLD, TIP, lambda *_a, **_k: huge) is False
    for body in (b"{}", b"null", b"1", b"[1]", b"[]", b'[{"sha":"short"}]', json.dumps([{"sha": OLD}]).encode(),
                 json.dumps([{"sha": TIP}] + [{"sha": OLD}] * 100).encode()):
        assert mf.is_forward(OLD, TIP, lambda *_a, _b=body, **_k: io.BytesIO(_b)) is False, body


def test_is_forward_offline_fails_closed():
    def offline(*_a, **_k):
        raise OSError("offline")
    assert mf.is_forward(OLD, TIP, offline) is False


def test_ancestry_pages_are_not_kept_in_the_etag_cache():
    mf._CACHE.clear()
    mf.is_forward(OLD, TIP, _history_net(120, installed_at=110))
    assert not any("&page=" in url for url in mf._CACHE)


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


def test_checked_tip_preserves_safe_http_rate_limit_diagnostic():
    import urllib.error

    def limited(request, timeout=0):
        raise urllib.error.HTTPError(request.full_url, 403, "private proxy detail",
                                    {"X-RateLimit-Remaining": "0"}, None)

    with pytest.raises(mf.FetchError, match="HTTP 403.*rate limit exhausted") as err:
        mf.latest_tip_checked(limited)
    assert "private proxy detail" not in str(err.value)
    assert mf.latest_tip(limited) is None


def test_checked_tip_rejects_malformed_sha_with_specific_reason():
    with pytest.raises(mf.FetchError, match="exact commit SHA"):
        mf.latest_tip_checked(Net(sha="bad"))


def test_rate_limit_includes_quota_and_reset_without_raw_headers():
    import urllib.error

    def limited(request, timeout=0):
        raise urllib.error.HTTPError(request.full_url, 403, "private",
                                    {"X-RateLimit-Remaining": "0", "X-RateLimit-Limit": "60",
                                     "X-RateLimit-Reset": "1893456000"}, None)

    with pytest.raises(mf.RateLimitError, match="0/60.*2030-01-01 00:00:00 UTC"):
        mf.latest_tip_checked(limited)
    assert mf.is_forward(OLD, TIP, limited) is False
    with pytest.raises(mf.RateLimitError):
        mf.is_forward(OLD, TIP, limited, raise_rate_limit=True)


def test_plain_permission_denial_is_not_a_rate_limit():
    import urllib.error
    def denied(request, timeout=0):
        raise urllib.error.HTTPError(request.full_url, 403, "denied", {}, None)
    with pytest.raises(mf.FetchError) as error:
        mf.latest_tip_checked(denied)
    assert not isinstance(error.value, mf.RateLimitError)


@pytest.mark.parametrize("late_eof", [False, True])
def test_archive_elapsed_budget_refuses_slow_chunks_and_late_eof(tmp_path, monkeypatch, late_eof):
    now = [0.0]
    reads = []
    monkeypatch.setattr(mf, "ARCHIVE_BUDGET_S", 10.0)
    monkeypatch.setattr(mf.time, "monotonic", lambda: now[0])
    archive = make_archive()

    class SlowReply(io.BytesIO):
        def read1(self, n):
            reads.append(n)
            now[0] += 6.0
            if late_eof:
                return super().read(n)
            return super().read(1)

    net = Net()

    def opener(request, timeout=0):
        if request.full_url.startswith("https://codeload.github.com/"):
            return SlowReply(archive)
        return net(request, timeout=timeout)

    with pytest.raises(mf.FetchError, match="time budget"):
        mf.fetch_stage(tmp_path, TIP, opener)
    assert len(reads) == 2
    assert list(tmp_path.iterdir()) == []


def test_archive_transfer_finishes_within_budget(tmp_path, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(mf, "ARCHIVE_BUDGET_S", 10.0)
    monkeypatch.setattr(mf.time, "monotonic", lambda: now[0])
    net = Net()

    class Reply(io.BytesIO):
        def read1(self, n):
            now[0] += 1.0
            return super().read(n)

    def opener(request, timeout=0):
        if request.full_url.startswith("https://codeload.github.com/"):
            return Reply(net.archive)
        return net(request, timeout=timeout)

    stage = mf.fetch_stage(tmp_path, TIP, opener)
    assert stage == tmp_path / TIP[:12]
    assert (stage / "src" / ".smoothcast-build").is_file()
    assert now[0] == 2.0
