"""Hermetic SSRF matrix for the URL-level egress policy (#2890, #702)."""
from __future__ import annotations

import socket

import egress
import pytest

PUB = "93.184.216.34"


def fake(*answers):
    def resolver(host, port, type=0):
        return [(socket.AF_INET, type, 6, "", (a, port)) for a in answers]
    return resolver


DENIED_ALWAYS = [
    "https://169.254.169.254/latest/meta-data", "https://[fd00:ec2::254]/", "https://100.100.100.200/",
    "https://[::ffff:169.254.169.254]/", "https://0.0.0.0/", "https://224.0.0.1/", "https://[::]/",
    "https://[64:ff9b::7f00:1]/", "https://[2002:7f00:1::]/",
]
LAN_ONLY = ["https://10.0.0.5/", "https://192.168.1.2/", "https://172.16.0.1/",
            "https://[fd12::1]/", "https://[fe80::1%25eth0]/", "https://169.254.1.1/", "https://[::ffff:10.0.0.1]/"]
LOOPBACK = ["https://127.0.0.1/", "https://[::1]/", "https://[::ffff:127.0.0.1]/"]
MALFORMED = ["", None, 5, "ftp://93.184.216.34/", "file:///etc/passwd", "gopher://93.184.216.34/",
             "https://user@93.184.216.34/", "https://u:p@93.184.216.34/", "https://93.184.216.34@10.0.0.1/",
             "https://93.184.216.34:0/", "https://93.184.216.34:99999/", "https://93.184.216.34\\@10.0.0.1/",
             "https://93.184.216.34/ x", "https:///path", "https://93.184.216.34/\n", "https://" + "a" * 3000]


def test_public_literal_allowed_with_default_port():
    t = egress.check_url(f"https://{PUB}/a")
    assert t == egress.Target("https", PUB, 443, (PUB,))
    assert egress.check_url(f"http://{PUB}:8080/", schemes=("http",)).port == 8080


@pytest.mark.parametrize("url", DENIED_ALWAYS)
def test_never_allowed_even_with_lan_and_loopback(url):
    for kw in ({}, {"allow_lan": True, "allow_loopback": True}):
        with pytest.raises(egress.EgressDenied):
            egress.check_url(url, **kw)


@pytest.mark.parametrize("url", LAN_ONLY)
def test_private_ranges_need_allow_lan(url):
    with pytest.raises(egress.EgressDenied):
        egress.check_url(url)
    with pytest.raises(egress.EgressDenied):
        egress.check_url(url, allow_loopback=True)
    assert egress.check_url(url, allow_lan=True)


@pytest.mark.parametrize("url", LOOPBACK)
def test_loopback_needs_its_own_flag(url):
    with pytest.raises(egress.EgressDenied):
        egress.check_url(url, allow_lan=True)
    assert egress.check_url(url, allow_loopback=True)


@pytest.mark.parametrize("url", MALFORMED)
def test_malformed_schemes_userinfo_and_ports_refused(url):
    with pytest.raises(egress.EgressDenied):
        egress.check_url(url, allow_lan=True, allow_loopback=True, schemes=("https",))


def test_lan_only_mode_refuses_public_and_cgnat():
    for url in (f"https://{PUB}/", "https://100.64.0.1/"):
        with pytest.raises(egress.EgressDenied):
            egress.check_url(url, allow_lan=True, allow_loopback=True, allow_public=False)


def test_scheme_allowlist_and_port_allowlist():
    with pytest.raises(egress.EgressDenied):
        egress.check_url(f"http://{PUB}/")
    with pytest.raises(egress.EgressDenied):
        egress.check_url(f"https://{PUB}:22/", ports=frozenset({443}))
    assert egress.check_url(f"https://{PUB}/", ports=frozenset({443}))


def test_names_need_a_resolver_and_every_answer_must_pass():
    with pytest.raises(egress.EgressDenied):
        egress.check_url("https://example.test/")
    assert egress.check_url("https://example.test/", resolver=fake(PUB)).addresses == (PUB,)
    for bad in ("10.0.0.1", "127.0.0.1", "169.254.169.254"):       # rebinding / mixed answers
        with pytest.raises(egress.EgressDenied):
            egress.check_url("https://example.test/", resolver=fake(PUB, bad))


def test_resolver_failure_and_empty_answer_fail_closed():
    def boom(*a, **k):
        raise socket.gaierror("nope")
    for resolver in (boom, fake()):
        with pytest.raises(egress.EgressDenied):
            egress.check_url("https://example.test/", resolver=resolver)


def test_redirect_hops_are_rechecked():
    base = f"https://{PUB}/start"
    assert egress.check_redirect(base, "/next", 1).host == PUB
    for loc in ("https://169.254.169.254/", "http://" + PUB + "/", "https://10.0.0.1/", "https://[::1]/",
                "//10.0.0.1/x", "", None):
        with pytest.raises(egress.EgressDenied):
            egress.check_redirect(base, loc, 1)
    with pytest.raises(egress.EgressDenied):
        egress.check_redirect(base, "/next", egress.MAX_REDIRECTS + 1)


# -- shared LAN predicate (lan_guard / mesh_model delegate here) -----------

BAD_LAN = ("169.254.169.254", "::ffff:169.254.169.254", "fd00:ec2::254", "100.100.100.200",
           "169.254.170.2", "64:ff9b::a00:1", "64:ff9b::c0a8:1", "64:ff9b:1::1",
           "2002:c0a8:101::1", "2001:0:4136:e378:8000:63bf:3fff:fdd2", "0.0.0.0", "::",
           "224.0.0.1", "ff02::1", "8.8.8.8", "1.2.3", "", None, 7)


def test_shared_lan_predicate_denies_metadata_and_wrappers():
    import lan_guard
    import mesh_model
    for bad in BAD_LAN:
        assert not egress.is_lan_address(bad), bad
        assert not lan_guard.is_lan_address(bad), bad
        assert not mesh_model.is_lan_address(bad), bad


def test_shared_lan_predicate_keeps_legitimate_lan():
    import lan_guard
    import mesh_model
    for ok in ("127.0.0.1", "10.1.2.3", "172.16.0.9", "192.168.1.50", "169.254.3.4"):
        assert egress.is_lan_address(ok) and lan_guard.is_lan_address(ok) and mesh_model.is_lan_address(ok)
    for ok in ("::1", "fe80::1%eth0", "fd12:3456::1", "::ffff:192.168.0.2"):
        assert egress.is_lan_address(ok) and lan_guard.is_lan_address(ok)
        assert not mesh_model.is_lan_address(ok)  # mesh wire format is dotted IPv4 only
    assert not egress.is_lan_address("::1", ipv6=False)


def test_mesh_fetchers_refuse_non_lan_peers():
    import mesh_files
    import mesh_library
    files = mesh_files.MeshFiles(lambda _k: None, lambda _k: [], lambda _k: None)
    fetcher = mesh_library.PeerFetcher()
    for url in ("http://169.254.169.254/mesh/file/x", "http://[64:ff9b::a00:1]:80/", "http://8.8.8.8/",
                "https://192.168.1.5/", "http://user@192.168.1.5/", "http://peer.local/"):
        with pytest.raises(OSError):
            files._open(url, "k", None, False)
        fetcher.set_peers([{"id": "p", "url": url}])
        with pytest.raises(OSError):
            fetcher("p", "/mesh/library", {})


def test_rfc1918_predicate_is_strict_and_native_peer_uses_it():
    from mesh_transport import PeerEndpoint
    for ok in ("10.0.0.1", "172.16.5.5", "172.31.255.255", "192.168.1.10"):
        assert egress.is_rfc1918(ok)
        assert PeerEndpoint(ok, 8888).address == ok
    for bad in ("127.0.0.1", "169.254.2.3", "172.32.0.1", "100.64.0.1", "8.8.8.8", "::1", "::ffff:10.0.0.1",
                "10.0.0.1%eth0", "peer.local", "", None, 5):
        assert not egress.is_rfc1918(bad), bad
        with pytest.raises(ValueError):
            PeerEndpoint(bad, 8888)


# Every user-directed fetcher in src/ and its egress status (#2890 acceptance). Keep in sync:
# the test below fails if a new network-opening module appears without an entry here.
UNMIGRATED_REASONS = {
    "playlist_formats.py": "playlist parsing: imports only url2pathname to read file:// entries; it never opens a URL or socket (audited Refs #9139)",
    "house_cli.py": "operator-typed target of their own SmoothCast server (name or localhost); no remote content is fetched on a third party's behalf",
    "mesh_http.py": "peers are numeric LAN literals gated by mesh_model.is_lan_address (shared egress predicate); no names, no redirects followed",
    "mesh_acquisition_fetch.py": "worker endpoint is a numeric LAN literal gated by mesh_model.is_lan_address (shared predicate); no redirects followed",
    "mesh_transport.py": "pinned-certificate native peers; endpoint restricted by egress.is_rfc1918, no redirects",
    "cast_discovery.py": "mDNS/zeroconf browse only; discovers devices and opens no URL or HTTP connection (audited #2890)",
    "dlna.py": "renderer URLs must be strict RFC 1918 IPv4 literals (egress.is_rfc1918), http only, no credentials, host pinned to the SSDP sender, http.client follows no redirects",
    "cli.py": "offline engine checks and local commands; opens no sockets and fetches no URL (audited #2890)",
    "exporters.py": "parses and writes local playlist files; file: locations are paths, nothing is fetched (audited #2890)",
    "magnet_sources.py": "static catalogue/tracker settings page; the browser fetches only same-origin settings, the server fetches nothing (audited #2890)",
    "portal.py": "inbound HTTP server and mDNS advertisement only; urlsplit parses the request path or Origin and makes no outbound connection (audited #2890)",
    "network_routes.py": "diagnostics: UDP route probe and TCP connect only to a validated RFC 1918 Cast receiver; HLS health urlopen is fixed 127.0.0.1 with a numeric port, no user URL",
    "server.py": "local HLS file server; inbound only, urlsplit used for path parsing and nothing is fetched (audited #2890)",
    "streamer.py": "only HTTPConnection is a health probe of the fixed 127.0.0.1 HLS port (int); no user URL",
    "lan_entry_check.py": "installer probe of the one selected room: the URL must be a private RFC 1918 IPv4 literal (PRIVATE_NETWORKS, no names, no credentials, path or query), the entry name must resolve exclusively to that address, http.client follows no redirects (#3747)",
    "link_tools.py": "fixed https address of one exact commit of this repository, no user-supplied URL, over catalogue_https's pinned public-only connection without redirects or a proxy; size and SHA-256 pinned in scripts/link_tools.json, nothing else is kept (#9905)",
    "link_acquisition.py": "sandboxed worker with its own link_egress policy (#588)",
    "native_youtube.py": "PyChromecast 13 lounge posts go to the fixed https YouTube URLs built into casttube, with a request timeout; no user-supplied URL (#9814)",
    "mesh_service.py": "inbound qualified-worker service on the trusted mesh; opens no outbound URL (audited #2890)",
}
# Fetch families the opener regex cannot see (no urlopen/HTTPConnection in the module) and the
# updater under setup/, which has its own official-host allow-list. Every file must exist.
FAMILY_REASONS = {
    "src/model_files.py": "speech and karaoke models: hf_hub_download of fixed huggingface.co repositories at a pinned revision, only after the host's press; every file is checked against a pinned SHA-256 and deleted when it differs; no user-supplied URL (#10196)",
    "src/art_source.py": "artwork: derives local image sources only; it never opens a URL or socket (audited #2890)",
    "src/update_release_notes.py": "release notes: parses the local CHANGELOG.md, never the network (audited #2890)",
    "src/mesh_file_wire.py": "only imports http.client.HTTPResponse for parsing a peer reply; the connection is opened by egress-gated mesh_files/mesh_library (audited #2890)",
    "src/find_extras.py": "daily source check: fixed public URLs fetched by an injected fetch() through the qualified link egress launcher; no user-supplied URL",
    "src/tracker_book.py": "tracker lists are fetched by an injected fetch() through the qualified link egress launcher (link_egress public-only proxy, hops re-checked per connection)",
    "src/link_egress.py": "link acquisition: public-only CONNECT proxy resolves the name itself, requires every answer public, connects to the checked IP and re-checks each new connection including redirect hops; egress.py reuses its is_public_address",
    "setup/managed_fetch.py": "updater: https and the two official GitHub hosts only (official_url), every redirect hop re-checked by _OfficialRedirects (#2890)",
    "setup/bootstrap.py": "one-shot developer/installer bootstrap, not a user-directed runtime fetcher: fixed Homebrew URL verified against a pinned SHA-256, and fixed msys2 release URLs from the GitHub API checked against the published .sha256 (no user-supplied URL; audited #2890)",
    "setup/auto_update.py": "updater verdict fetch: routed through managed_fetch.default_open, official hosts only (#2890)",
}
MIGRATED = {"house_fetch.py", "mesh_files.py", "mesh_library.py", "lan_guard.py", "mesh_model.py", "link_egress.py",
            "media_servers_http.py"}


def test_every_fetcher_is_migrated_or_documented():
    import re
    from pathlib import Path
    src = Path(__file__).resolve().parent.parent / "src"
    pattern = re.compile(r"urlopen\(|HTTPS?Connection\(|urllib\.request|\brequests\.(get|post)")
    openers = {p.name for p in src.glob("*.py") if pattern.search(p.read_text(encoding="utf-8"))}
    unknown = openers - MIGRATED - set(UNMIGRATED_REASONS) - {"egress.py"}
    assert not unknown, f"network-opening modules need egress.check_url or a reason: {sorted(unknown)}"
    assert all(len(r) > 20 for r in UNMIGRATED_REASONS.values())


def test_dlna_renderer_hosts_are_strict_rfc1918():
    import dlna
    for ok in ("10.1.2.3", "172.16.0.9", "192.168.1.20"):
        assert dlna._url(f"http://{ok}:49152/d.xml", expected_host=ok)[0] == ok
    for bad in ("127.0.0.1", "169.254.1.10", "100.64.0.1", "198.18.0.1", "192.0.2.5", "8.8.8.8",
                "239.0.0.1", "0.0.0.0", "peer.local"):
        with pytest.raises(dlna.DlnaError):
            dlna._url(f"http://{bad}/d.xml")
    with pytest.raises(dlna.DlnaError):
        dlna._url("http://192.168.1.20@10.0.0.1/")
    with pytest.raises(dlna.DlnaError):
        dlna._url("https://192.168.1.20/d.xml")
    with pytest.raises(dlna.DlnaError):
        dlna._url("http://192.168.1.20/d.xml", expected_host="192.168.1.21")


def test_family_reasons_point_at_real_files_and_updater_is_guarded():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    for rel, reason in FAMILY_REASONS.items():
        assert (root / rel).is_file(), rel
        assert len(reason) > 20
    for rel in ("setup/managed_fetch.py", "setup/auto_update.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "urllib.request.urlopen(" not in text, f"{rel} must use the guarded opener"
    setup_openers = {p.name for p in (root / "setup").glob("*.py")
                     if "urlopen(" in p.read_text(encoding="utf-8")} - {"bootstrap.py"}
    assert not setup_openers, f"setup modules opening URLs need the official-host guard: {sorted(setup_openers)}"
