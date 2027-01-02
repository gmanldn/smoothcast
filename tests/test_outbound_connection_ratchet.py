"""Ratchet (#702): every place src opens an outbound network connection by hand.

Public-internet fetches must go through the one egress policy (``egress.check_url`` and
``check_redirect``). The only hand-built connections allowed are LAN, loopback or
receiver-directed ones listed below; adding another, or any HTTPS/urlopen/requests
client, must be a deliberate, reviewed edit here.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CALLS = {"urlopen", "HTTPConnection", "HTTPSConnection", "create_connection"}
PUBLIC_CLIENTS = {"urlopen", "HTTPSConnection"}
BANNED_IMPORTS = {"requests", "httpx", "aiohttp", "urllib3"}
# (file, call) -> count. All reviewed as LAN / loopback / receiver-directed, not public fetches.
ALLOWED = {
    ("cast_agent_client.py", "create_connection"): 1,  # Windows private token-authenticated loopback IPC
    ("dlna.py", "HTTPConnection"): 2,                 # UPnP renderer on the LAN
    ("house_cli.py", "HTTPConnection"): 1,            # loopback control of the local node
    ("lan_entry_check.py", "HTTPConnection"): 3,      # probes the node's own LAN entry URL
    ("local_api_transport.py", "create_connection"): 1,  # loopback daemon API
    ("media_servers_http.py", "HTTPConnection"): 1,   # the host's own media server, home addresses only
    ("mesh_acquisition_fetch.py", "HTTPConnection"): 1,  # trusted mesh peer
    ("mesh_http.py", "HTTPConnection"): 1,            # trusted mesh peer
    ("mesh_library.py", "HTTPConnection"): 1,         # trusted mesh peer
    ("mesh_subtitles.py", "HTTPConnection"): 1,       # mesh peer that holds the film, home addresses only (#10756)
    ("mesh_visibility.py", "create_connection"): 1,   # peer reachability probe
    ("streamer.py", "HTTPConnection"): 1,             # the node's own stream URL
}

# The one recorded banned-client exception, owner approved 26 Dec 2026: PyChromecast 13 offers no
# per-request timeout and Python 3.10 stays supported, so native_youtube.py posts casttube's fixed
# YouTube lounge URLs with its own timeout (#9814, #9888). One import and one post; nothing else.
ALLOWED_IMPORTS = ["native_youtube.py:requests", "native_youtube.py:requests.post"]


def _scan() -> tuple[dict[tuple[str, str], int], list[str]]:
    found: dict[tuple[str, str], int] = {}
    imports: list[str] = []
    for path in sorted((ROOT / "src").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call):
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
                if name in CALLS:
                    found[(path.name, name)] = found.get((path.name, name), 0) + 1
            elif isinstance(node, ast.Attribute) and getattr(node.value, "id", "") in BANNED_IMPORTS:
                imports.append(f"{path.name}:{node.value.id}.{node.attr}")
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                imports += [f"{path.name}:{n}" for n in names if n.split(".")[0] in BANNED_IMPORTS]
    return found, imports


def test_outbound_connections_match_the_reviewed_inventory():
    found, _ = _scan()
    assert found == ALLOWED


def test_no_public_internet_client_is_built_outside_the_egress_policy():
    found, imports = _scan()
    assert not {key for key in found if key[1] in PUBLIC_CLIENTS}
    assert sorted(imports) == ALLOWED_IMPORTS
    assert not any(name == "egress.py" for name, _ in found)


def test_scan_descends_into_source_subpackages(tmp_path, monkeypatch):
    # A module in a subpackage (src/smoothcast_assets/...) is still src: it must not be a blind spot.
    pkg = tmp_path / "src" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "fetch.py").write_text("import http.client\nhttp.client.HTTPSConnection('x')\nimport requests\n",
                                  encoding="utf-8")
    monkeypatch.setitem(globals(), "ROOT", tmp_path)
    found, imports = _scan()
    assert found == {("fetch.py", "HTTPSConnection"): 1}
    assert imports == ["fetch.py:requests"]
