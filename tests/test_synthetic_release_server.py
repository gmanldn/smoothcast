"""Scripted loopback release service for updater scenarios (#5104)."""
import json
import urllib.error
import urllib.request

import pytest

from synthetic_release_server import SyntheticReleaseServer, sha256_of

SHA_A, SHA_B = "a" * 40, "b" * 40


def get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read()


def test_refuses_non_loopback_bind():
    with pytest.raises(ValueError):
        SyntheticReleaseServer(host="0.0.0.0")


def test_moving_tip_returns_scripted_revisions_in_order_then_repeats_last():
    with SyntheticReleaseServer() as srv:
        srv.script("/tip", [{"sha": SHA_A}, {"sha": SHA_B}])
        seen = [json.loads(get(srv.url + "/tip")[2])["sha"] for _ in range(3)]
    assert seen == [SHA_A, SHA_B, SHA_B]


def test_rate_limit_and_forbidden_faults_carry_retry_after():
    with SyntheticReleaseServer() as srv:
        srv.script("/tip", [srv.fault(429, retry_after=7), srv.fault(403), {"sha": SHA_A}])
        s1, h1, _ = get(srv.url + "/tip")
        s2, _, _ = get(srv.url + "/tip")
        s3, _, _ = get(srv.url + "/tip")
    assert (s1, h1["Retry-After"], s2, s3) == (429, "7", 403, 200)


def test_bad_hash_artifact_differs_from_advertised_digest():
    body = b"release-bytes"
    with SyntheticReleaseServer() as srv:
        srv.artifact("/a.tar", body, corrupt=True)
        _, _, served = get(srv.url + "/a.tar")
        assert srv.digests["/a.tar"] == sha256_of(body)
    assert sha256_of(served) != sha256_of(body)


def test_unscripted_path_is_404_and_every_request_is_logged():
    with SyntheticReleaseServer() as srv:
        assert get(srv.url + "/nope")[0] == 404
        assert srv.requests == [("GET", "/nope")]


def test_server_error_fault_is_scripted():
    with SyntheticReleaseServer() as srv:
        srv.script("/slow", [srv.fault(503)])
        assert get(srv.url + "/slow")[0] == 503
