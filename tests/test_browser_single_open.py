"""One tab per interactive launch (#3841): fake opener, fake clock, no real browser."""
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "setup"), str(ROOT / "src")]
import browser_open  # noqa: E402
import daemon_launch  # noqa: E402

URL = "http://192.168.0.200:8080/"
ENDPOINT = {"url": URL, "pid": 1}


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _guard(tmp_path, env=None, clock=None):
    opened = []
    guard = browser_open.single_open(lambda url: opened.append(url) or True,
                                     marker=tmp_path / "state" / "m.json", clock=clock or Clock(),
                                     env={} if env is None else env)
    return guard, opened


def test_first_launch_opens_once(tmp_path):
    guard, opened = _guard(tmp_path)
    assert guard(URL) is True
    assert len(opened) == 1 and opened[0].startswith(URL + "#sc-launch=")


def test_repeated_launch_within_ttl_opens_nothing_more(tmp_path):
    clock = Clock()
    guard, opened = _guard(tmp_path, clock=clock)
    guard(URL)
    clock.now += browser_open.OPEN_TTL_S - 1
    assert guard(URL) is True
    assert guard("http://smoothcast.local/") is True
    assert len(opened) == 1 and opened[0].startswith(URL + "#sc-launch=")


def test_launch_after_ttl_opens_again(tmp_path):
    clock = Clock()
    guard, opened = _guard(tmp_path, clock=clock)
    guard(URL)
    clock.now += browser_open.OPEN_TTL_S + 1
    guard(URL)
    assert len(opened) == 2 and all(url.startswith(URL + "#sc-launch=") for url in opened)


def test_two_launcher_processes_share_one_marker(tmp_path):
    clock = Clock()
    first, opened = _guard(tmp_path, clock=clock)
    second = browser_open.single_open(lambda url: opened.append("second") or True,
                                      marker=tmp_path / "state" / "m.json", clock=clock, env={})
    first(URL)
    second(URL)
    assert len(opened) == 1 and opened[0].startswith(URL + "#sc-launch=")


def test_headless_env_never_opens(tmp_path):
    guard, opened = _guard(tmp_path, env={browser_open.BROWSER_FREE_ENV: "1"})
    assert guard(URL) is False
    assert opened == []


def test_failed_open_does_not_burn_the_ttl(tmp_path):
    results = iter([False, True])
    calls = []
    guard = browser_open.single_open(lambda url: calls.append(url) or next(results),
                                     marker=tmp_path / "m.json", clock=Clock(), env={})
    guard(URL)
    guard(URL)
    assert len(calls) == 2 and all(url.startswith(URL + "#sc-launch=") for url in calls)


def test_unwritable_marker_fails_closed_without_opening(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    opened = []
    guard = browser_open.single_open(lambda url: opened.append(url) or True,
                                     marker=blocker / "m.json", clock=Clock(), env={})
    assert guard(URL) is False and opened == []


def test_both_launcher_paths_announce_through_one_guard(tmp_path, monkeypatch):
    """announce() reached by start (spawn) and attach (service/relaunch) opens exactly one tab."""
    monkeypatch.delenv(daemon_launch.BROWSER_FREE_ENV, raising=False)
    guard, opened = _guard(tmp_path)
    daemon_launch.announce(ENDPOINT, out=io.StringIO(), opener=guard, open_browser=True)
    daemon_launch.announce(ENDPOINT, out=io.StringIO(), opener=guard, open_browser=True)
    assert len(opened) == 1 and opened[0].startswith(URL + "#sc-launch=")


def test_quiet_and_browser_free_announce_never_open(tmp_path, monkeypatch):
    guard, opened = _guard(tmp_path)
    monkeypatch.delenv(daemon_launch.BROWSER_FREE_ENV, raising=False)
    daemon_launch.announce(ENDPOINT, out=io.StringIO(), opener=guard, open_browser=False)
    monkeypatch.setenv(daemon_launch.BROWSER_FREE_ENV, "1")
    daemon_launch.announce(ENDPOINT, out=io.StringIO(), opener=guard, open_browser=True)
    assert opened == []


def test_restart_bounce_is_quiet(tmp_path, monkeypatch):
    import auto_update
    import update_action
    monkeypatch.delenv("SMOOTHCAST_NO_BROWSER", raising=False)
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    import launch
    monkeypatch.setattr(launch, "desktop_command", lambda command: command)
    seen = []
    monkeypatch.setattr(auto_update.subprocess, "Popen", lambda args, **kw: seen.append(args))
    auto_update.relaunch(tmp_path, quiet=False)
    assert "--minimised" in seen[0]
    (tmp_path / "sc.py").write_text("#\n")
    monkeypatch.setattr(update_action.subprocess, "Popen", lambda args, **kw: seen.append(args))
    assert update_action.spawn_relaunch(tmp_path)
    assert seen[1][-1] == "--minimised"


def test_live_tab_renews_lease_and_later_launch_requests_refresh(tmp_path):
    from browser_single_open import heartbeat
    clock = Clock()
    guard, opened = _guard(tmp_path, clock=clock)
    marker = tmp_path / "state" / "m.json"
    guard(URL)
    token = opened[0].split("#sc-launch=")[1]
    assert heartbeat(token, marker=marker, clock=clock) == ""
    for _ in range(5):
        clock.now += 60
        assert heartbeat(token, marker=marker, clock=clock) == ""
    assert guard(URL) is True and len(opened) == 1
    request = heartbeat(token, marker=marker, clock=clock)
    assert request and request != token
    assert heartbeat("f" * 32, marker=marker, clock=clock) is None
    assert json.loads(marker.read_text())["token"] == token
    clock.now += browser_open.OPEN_TTL_S + 1
    # A previously proven tab survives a bounded update/background gap.
    assert guard(URL) is True and len(opened) == 1
    from browser_single_open import RENEWED_TTL_S
    clock.now += RENEWED_TTL_S - browser_open.OPEN_TTL_S
    assert guard(URL) is True and len(opened) == 2
    assert heartbeat(token, marker=marker, clock=clock) is None


def test_owner_loopback_replaces_old_lan_tab_lease(tmp_path):
    from browser_single_open import heartbeat
    clock = Clock()
    guard, opened = _guard(tmp_path, clock=clock)
    marker = tmp_path / "state" / "m.json"
    guard(URL)
    old_token = opened[0].split("#sc-launch=")[1]
    local = "http://127.0.0.1:8080/"
    assert guard(local)
    assert len(opened) == 2 and opened[1].startswith(local + "#sc-launch=")
    assert heartbeat(old_token, marker=marker, clock=clock) is None
    assert guard(local) and len(opened) == 2


def test_default_web_launcher_shares_the_tab_lease(tmp_path, monkeypatch):
    import web_launch

    guard, opened = _guard(tmp_path)
    monkeypatch.setattr(browser_open, "launch_opener", lambda: guard)
    assert web_launch.open_web_ui(URL)
    assert web_launch.open_web_ui(URL)
    assert len(opened) == 1


def test_closed_tab_releases_its_lease_so_a_reopen_is_immediate(tmp_path):
    from browser_single_open import heartbeat, release
    clock = Clock()
    guard, opened = _guard(tmp_path, clock=clock)
    marker = tmp_path / "state" / "m.json"
    guard(URL)
    token = opened[0].split("#sc-launch=")[1]
    heartbeat(token, marker=marker, clock=clock)
    assert release(token, marker=marker) is True
    assert release(token, marker=marker) is True  # idempotent
    assert guard(URL) and len(opened) == 2  # no TTL wait after a real close


def test_stale_or_invalid_token_never_releases_a_newer_lease(tmp_path):
    from browser_single_open import heartbeat, release
    clock = Clock()
    guard, opened = _guard(tmp_path, clock=clock)
    marker = tmp_path / "state" / "m.json"
    guard(URL)
    old = opened[0].split("#sc-launch=")[1]
    assert release(old, marker=marker) is True
    guard(URL)
    new = opened[1].split("#sc-launch=")[1]
    heartbeat(new, marker=marker, clock=clock)
    for bad in (old, "f" * 32, "", "zz", None, 5):
        assert release(bad, marker=marker) is False
    assert guard(URL) and len(opened) == 2  # newer lease still owns the tab


def test_a_reloading_tab_revives_its_released_lease_on_its_next_pulse(tmp_path):
    from browser_single_open import heartbeat, release
    clock = Clock()
    guard, opened = _guard(tmp_path, clock=clock)
    marker = tmp_path / "state" / "m.json"
    guard(URL)
    token = opened[0].split("#sc-launch=")[1]
    heartbeat(token, marker=marker, clock=clock)
    release(token, marker=marker)  # pagehide fires on reload too
    assert heartbeat(token, marker=marker, clock=clock) == ""
    assert guard(URL) and len(opened) == 1  # refresh requested, no duplicate


def test_release_route_is_declared_documented_and_beaconed_on_pagehide():
    import api_spec
    import portal_launcher_tab
    import portal_routing
    route = portal_routing.match("POST", "/api/launch-tab/release")
    assert route and route.handler == "launch_tab_release" and not route.auth and not route.csrf
    assert "/api/launch-tab/release" in api_spec.PATHS
    script = portal_launcher_tab.SCRIPT
    assert 'addEventListener("pagehide"' in script and "navigator.sendBeacon" in script
    assert "persisted" in script
