"""Real managed_fetch.is_forward against the scripted release service: rollback is never an update (#6979)."""
import sys
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import managed_fetch as mf  # noqa: E402
from synthetic_release_server import SyntheticReleaseServer  # noqa: E402

A, B, C = "a" * 40, "b" * 40, "c" * 40
PAGE = "/repos/gmanldn/smoothcast/commits?sha={tip}&per_page=100&page=1"


def _opener(server):
    return lambda request, timeout: urllib.request.urlopen(
        server.url + request.full_url.split("api.github.com", 1)[1], timeout=timeout)


def _history(srv, tip, shas):
    srv.script(PAGE.format(tip=tip), [[{"sha": s} for s in shas]])


def test_newer_tip_whose_history_contains_the_installed_commit_is_forward():
    with SyntheticReleaseServer() as srv:
        _history(srv, B, [B, A])
        assert mf.is_forward(A, B, _opener(srv)) is True


def test_rewound_or_rewritten_develop_is_not_forward():
    with SyntheticReleaseServer() as srv:
        _history(srv, C, [C])            # a tip that no longer contains the installed commit
        assert mf.is_forward(A, C, _opener(srv)) is False


def test_history_that_does_not_start_at_the_tip_is_refused():
    with SyntheticReleaseServer() as srv:
        _history(srv, B, [A, B])
        assert mf.is_forward(A, B, _opener(srv)) is False


def test_rate_limited_walk_fails_closed_or_surfaces_the_limit_when_asked():
    with SyntheticReleaseServer() as srv:
        srv.script(PAGE.format(tip=B), [srv.fault(429, retry_after=1)])
        assert mf.is_forward(A, B, _opener(srv)) is False
        with pytest.raises(mf.RateLimitError):
            mf.is_forward(A, B, _opener(srv), raise_rate_limit=True)
