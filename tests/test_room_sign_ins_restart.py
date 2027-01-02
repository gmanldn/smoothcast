"""The real service is stopped and started again: same PIN, same people, nothing leaked (#10860)."""
from __future__ import annotations

import http.client
import json
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import headless_e2e as e2e
from daemon_isolation import guarded

pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux loopback aliases")]


class Service:
    def __init__(self, box, pin_required: bool) -> None:
        self.box, self.required, self.proc = box, pin_required, None
        self.pid = self.last_pid = 0

    def start(self) -> None:
        env = {**self.box.service_env(0), "SMOOTHCAST_PORTAL_PIN_REQUIRED": "1" if self.required else "0"}
        del env["SMOOTHCAST_PIN"], env["SMOOTHCAST_RECEIVER"]
        err = self.box.root / "service.err"
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "sc.py"), "--core"], cwd=self.box.root, env=env,
                                     stdout=err.open("ab"), stderr=subprocess.STDOUT, start_new_session=True)
        self.proc.err_path = err
        if not e2e.wait_for_socket(self.box, self.proc, timeout=60):
            raise AssertionError("the service did not come up:\n" + e2e.stop_process(self.proc)[-2000:])

    def stop(self) -> None:
        self.last_pid = self.pid
        if self.proc is not None:
            e2e.stop_process(self.proc, timeout=20)
            self.proc = None

    @property
    def pin(self) -> str | None:
        """What the launcher reads; the service publishes it just after it starts to answer."""
        path, deadline = self.box.socket_path.with_name("core.json"), time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                published = json.loads(path.read_text())
            except (OSError, ValueError):
                published = {}
            if published.get("pid") and published["pid"] != self.last_pid:
                self.pid = published["pid"]
                return published.get("pin")
            time.sleep(0.05)
        raise AssertionError("the service never published its address")


def _ask(box, method, path, body=None, *, cookie="", csrf="", build="", address="127.0.0.2"):
    """A browser on another address than the host's, so an ordinary guest."""
    origin = f"127.0.0.1:{box.portal_port}"
    headers = {"Host": origin, "Origin": f"http://{origin}", "Sec-Fetch-Mode": "cors", "Cookie": cookie,
               "X-CSRF-Token": csrf, "X-SmoothCast-Client-Schema": "1", "X-SmoothCast-Client-Build": build,
               "Content-Type": "application/json"}
    conn = http.client.HTTPConnection("127.0.0.1", box.portal_port, timeout=30, source_address=(address, 0))
    try:
        conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
        reply = conn.getresponse()
        raw = reply.read()
        return reply.status, raw, reply.headers.get("Set-Cookie", "").split(";", 1)[0]
    finally:
        conn.close()


def _contents(root: Path) -> dict[Path, bytes]:
    """Every ordinary file. One that the stopping service removes meanwhile holds nothing any more."""
    out = {}
    for path in root.rglob("*"):
        try:
            if path.is_file() and not path.is_symlink():
                out[path] = path.read_bytes()
        except FileNotFoundError:
            continue
    return out


@pytest.mark.parametrize("pin_required", [True, False], ids=["with-a-PIN", "without-a-PIN"])
def test_a_guest_is_back_after_the_service_restarts_and_no_secret_is_left_lying_about(pin_required):
    box = guarded(e2e.Sandbox())
    service = Service(box, pin_required)
    secrets: set[str] = set()
    try:
        service.start()
        pin = service.pin
        assert (pin is not None) is pin_required
        build = json.loads(_ask(box, "GET", "/api/config")[1])["build"]

        def join(name, address):
            status, raw, cookie = _ask(box, "POST", "/api/login", {"pin": pin or "", "name": name}, build=build,
                                       address=address)
            assert status == 200, raw
            csrf = json.loads(raw)["csrf"]
            secrets.update((cookie.partition("=")[2], csrf))
            return cookie, csrf

        cookie, csrf = join("Ann", "127.0.0.2")
        service.stop()
        service.start()
        assert service.pin == pin
        status, raw, fresh = _ask(box, "GET", "/api/session", cookie=cookie, build=build)
        back = json.loads(raw)
        assert status == 200 and back["participant"]["name"] == "Ann" and back["limited"] is False, raw
        secrets.update((fresh.partition("=")[2], back["csrf"]))
        assert fresh not in ("", cookie) and back["csrf"] != csrf
        assert _ask(box, "GET", "/api/session", cookie=cookie, build=build)[0] == 401
        assert _ask(box, "POST", "/api/profile", {"name": "Anna"}, cookie=fresh, csrf=back["csrf"], build=build)[0] == 200

        # The export, the diagnostics file, every log and every other file: none of them holds a secret.
        host, host_csrf = join("Host", "127.0.0.1")
        status, exported, _cookie = _ask(box, "GET", "/api/export", cookie=host, csrf=host_csrf, build=build,
                                         address="127.0.0.1")
        assert status == 200
        (box.root / "export.bin").write_bytes(exported)
        bundle = box.root / "diagnostics.json"
        made = subprocess.run([sys.executable, str(ROOT / "src" / "cli.py"), "diagnose", "--out", str(bundle)],
                              env=box.env(), cwd=box.root, capture_output=True, text=True, timeout=60)
        assert bundle.exists(), made.stderr[-1500:]
        service.stop()
        files = _contents(box.root)
        saved = [path for path in files if path.name == "sign-ins.json"]
        assert len(saved) == 1 and len(files) > 5
        holding = [str(path.relative_to(box.root)) for path, content in files.items()
                   if any(secret.encode() in content for secret in secrets)]
        assert holding == []
        if pin:
            may_hold = {"sign-ins.json", "core.json"}    # both private to this user
            word = re.compile(rb"(?<![0-9a-zA-Z.])" + pin.encode() + rb"(?![0-9a-zA-Z])")
            assert [str(path.relative_to(box.root)) for path, content in files.items()
                    if path.name not in may_hold and word.search(content)] == []
    finally:
        service.stop()
        box.close()
