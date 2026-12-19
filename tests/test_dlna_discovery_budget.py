"""Deterministic DLNA discovery deadlines and stale GUI rescan protection.

No real SSDP traffic, GTK window, receiver, or user desktop is touched.
"""
from __future__ import annotations

import socket
import sys
import textwrap
import threading
import time
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import dlna
import errors
from async_jobs import UserFacingError
from gui_source import main_window_methods, requires_gui_modules


DESCRIPTION = b"""<?xml version="1.0"?>
<root><device><deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>
<friendlyName>Fast TV</friendlyName><serviceList><service>
<serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType>
<controlURL>/upnp/control</controlURL>
</service></serviceList></device></root>"""


class FakeSsdpSocket:
    def __init__(self, replies):
        self.replies = list(replies)
        self.timeout = 0.0
        self.sent = b""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def setsockopt(self, *_):
        pass

    def bind(self, *_):
        pass

    def sendto(self, query, _address):
        self.sent = query

    def settimeout(self, timeout):
        self.timeout = timeout

    def recvfrom(self, _limit):
        if self.replies:
            return self.replies.pop(0)
        # Simulate a socket waiting for the remainder of its timeout.
        time.sleep(min(0.01, self.timeout))
        raise socket.timeout()


def reply(ip):
    url = f"http://{ip}:1400/desc.xml"
    return (f"HTTP/1.1 200 OK\r\nLOCATION: {url}\r\n\r\n".encode(), (ip, 1900))


class DeadlineTests(unittest.TestCase):
    def test_fast_tv_survives_several_slow_descriptions_and_global_budget(self):
        fake = FakeSsdpSocket([reply("192.168.12.10"), reply("192.168.12.11"),
                               reply("192.168.12.12"), reply("192.168.12.13")])
        invoked = []
        def fetch(url, *, expected_host, timeout=4.0):
            invoked.append((expected_host, timeout))
            if expected_host == "192.168.12.13":
                return DESCRIPTION
            release.wait(5.0)   # a description that outlives the whole scan budget
            return DESCRIPTION
        release = threading.Event()
        self.addCleanup(release.set)
        started = time.monotonic()
        with mock.patch.object(dlna.socket, "socket", return_value=fake), \
             mock.patch.object(dlna, "_http_get", side_effect=fetch):
            found = dlna.discover(timeout=0.5)
        elapsed = time.monotonic() - started
        # Slow fetches are held until cleanup, so returning before then proves the
        # scan did not wait for them; the bound only catches a hang and cannot flake
        # under host load (the old 0.73 s bound left 0.23 s of slack).
        self.assertLess(elapsed, 3.0, "slow UPnP descriptions exceeded the scan budget")
        self.assertEqual([device.host for device in found], ["192.168.12.13"])
        self.assertIn(b"\r\nHOST:", fake.sent)
        self.assertTrue(all(0 < t <= 0.5 for _, t in invoked))

    def test_description_fetch_starts_before_the_last_ssdp_reply(self):
        first = reply("192.168.12.10")
        second = reply("192.168.12.20")
        off_sender = (reply("192.168.12.30")[0], ("192.168.12.99", 1900))
        first_get_started = threading.Event()
        fetches = []

        class GatedSsdp(FakeSsdpSocket):
            overlapped = False

            def recvfrom(self, limit):
                if len(self.replies) == 1:
                    self.overlapped = first_get_started.wait(0.2)
                return super().recvfrom(limit)

        fake = GatedSsdp([first, first, off_sender, second])

        def fetch(url, *, expected_host, timeout):
            fetches.append((url, expected_host, timeout))
            if expected_host == "192.168.12.10":
                first_get_started.set()
            return DESCRIPTION

        started = time.monotonic()
        with (
            mock.patch.object(dlna.socket, "socket", return_value=fake),
            mock.patch.object(dlna, "_http_get", side_effect=fetch),
        ):
            devices = dlna.discover(timeout=0.8)
        self.assertTrue(fake.overlapped, "SSDP waited for its full window before starting a GET")
        self.assertEqual([d.host for d in devices], ["192.168.12.10", "192.168.12.20"])
        self.assertCountEqual([entry[1] for entry in fetches], ["192.168.12.10", "192.168.12.20"])
        self.assertTrue(all(0.0 < timeout <= 0.8 for _, _, timeout in fetches))
        self.assertLess(time.monotonic() - started, 30)  # hang guard only

    def test_invalid_off_lan_descriptions_are_skipped_before_fetch(self):
        fake = FakeSsdpSocket([reply("8.8.8.8"), reply("192.168.12.42")])
        with mock.patch.object(dlna.socket, "socket", return_value=fake), \
             mock.patch.object(dlna, "_http_get", return_value=DESCRIPTION) as fetch:
            devices = dlna.discover(timeout=0.2)
        self.assertEqual([d.host for d in devices], ["192.168.12.42"])
        self.assertEqual(fetch.call_count, 1)

    def test_timeout_has_lower_and_upper_bounds(self):
        with mock.patch.object(dlna.socket, "socket", return_value=FakeSsdpSocket([])):
            start = time.monotonic()
            self.assertEqual(dlna.discover(timeout=0), [])
            self.assertLess(time.monotonic() - start, 30)  # hang guard only

    def test_deadline_keeps_fast_unique_targets_and_ignores_late_description(self):
        class Clock:
            now = 0.0

            def monotonic(self):
                return self.now

        clock = Clock()
        slow = "http://192.168.12.10:1400/slow.xml"
        fast_a = "http://192.168.12.20:1400/a.xml"
        fast_b = "http://192.168.12.20:1400/b.xml"

        def ssdp_reply(location, sender):
            payload = (f"HTTP/1.1 200 OK\r\nLOCATION: {location}\r\n\r\n").encode()
            return payload, (sender, 1900)

        class DeadlineSocket(FakeSsdpSocket):
            def recvfrom(self, limit):
                if self.replies:
                    return self.replies.pop(0)
                clock.now = 0.4  # the SSDP window closes halfway through the scan
                raise socket.timeout()

        fake = DeadlineSocket([ssdp_reply(slow, "192.168.12.10"),
                               ssdp_reply(fast_a, "192.168.12.20"),
                               ssdp_reply(fast_b, "192.168.12.20")])
        delayed = {}

        class Scope:
            cancelled = False

            def cancel(self):
                self.cancelled = True

        class Runtime:
            def scope(self, *, deadline):
                self.task_scope = Scope()
                return self.task_scope

            def submit(self, _kind, scope, work):
                future = Future()
                location, sender = work.__defaults__
                if location == slow:
                    future.set_running_or_notify_cancel()
                    delayed.update(future=future, work=work, scope=scope)
                else:
                    future.set_result(work(scope))
                return future

        runtime = Runtime()

        def deadline_wait(futures, *, timeout):
            assert timeout == 0.4
            clock.now += timeout
            completed = {future for future in futures if future.done()}
            return completed, set(futures) - completed

        def parse(_xml, location, sender):
            return dlna.Renderer(
                name="Fast TV", host=sender, location=location,
                transport_url=f"http://{sender}:1400/upnp/control",
                transport_service="urn:schemas-upnp-org:service:AVTransport:1",
            )

        with (
            mock.patch.object(dlna.socket, "socket", return_value=fake),
            mock.patch.object(dlna, "time", SimpleNamespace(monotonic=clock.monotonic)),
            mock.patch.object(dlna.task_runtime, "shared", return_value=runtime),
            mock.patch.object(dlna, "wait", side_effect=deadline_wait),
            mock.patch.object(dlna, "_http_get", return_value=DESCRIPTION),
            mock.patch.object(dlna, "parse_renderer", side_effect=parse),
        ):
            found = dlna.discover(timeout=0.8)

        self.assertEqual([(device.name, device.host) for device in found],
                         [("Fast TV", "192.168.12.20")])
        self.assertTrue(runtime.task_scope.cancelled)
        before_late_completion = list(found)
        delayed_result = delayed["work"](delayed["scope"])
        delayed["future"].set_result(delayed_result)
        self.assertEqual(found, before_late_completion)

    def test_real_nested_description_path_survives_saturated_network_pool(self):
        # #3872: the real dlna.discover runs inside a discovery protocol worker
        # and nests its description GETs; a saturated general network pool and
        # several slow descriptions must not starve the fast renderer.
        import device_discovery_core
        import task_runtime

        runtime = task_runtime.Runtime()
        release = threading.Event()
        self.addCleanup(runtime.shutdown)
        self.addCleanup(release.set)
        busy = [threading.Event() for _ in range(task_runtime.LIMITS["network"])]
        for ready in busy:
            runtime.submit("network", runtime.scope(),
                           lambda _s, ready=ready: (ready.set(), release.wait(5)))
        self.assertTrue(all(ready.wait(2) for ready in busy))

        fake = FakeSsdpSocket([reply("192.168.12.10"), reply("192.168.12.11"),
                               reply("192.168.12.12"), reply("192.168.12.13")])

        def fetch(url, *, expected_host, timeout=4.0):
            if expected_host != "192.168.12.13":
                release.wait(5.0)  # outlives the scan budget
            return DESCRIPTION

        started = time.monotonic()
        with mock.patch.object(dlna.socket, "socket", return_value=fake), \
             mock.patch.object(dlna.task_runtime, "shared", return_value=runtime), \
             mock.patch.object(dlna, "_http_get", side_effect=fetch):
            cast, renderers = device_discovery_core.scan_receivers(
                lambda: [], lambda: dlna.discover(timeout=0.5), runtime)
        self.assertLess(time.monotonic() - started, 3.0)  # hang guard only
        self.assertEqual(cast, [])
        self.assertEqual([device.host for device in renderers], ["192.168.12.13"])


class RescanOwnershipTests(unittest.TestCase):
    def make_window(self, *, cast_scan=None, dlna_discover=None):
        code = main_window_methods()["scan_devices"]
        callbacks = []

        class InlineScope:
            def cancel(self):
                pass

        class InlineRuntime:
            def scope(self, **_kwargs):
                return InlineScope()

            def submit(self, _kind, scope, work):
                future = Future()
                future.set_result(work(scope))
                return future

        class Async:
            @staticmethod
            def run(work, done=None, failed=None, **_kwargs):
                callbacks.append((work, done, failed))
        namespace = {"Async": Async,
                     "castctl": SimpleNamespace(scan=cast_scan or (lambda: [])),
                     "dlna": SimpleNamespace(discover=dlna_discover or (lambda: [])),
                     "task_runtime": SimpleNamespace(shared=lambda: InlineRuntime()),
                     "errors": errors, "UserFacingError": UserFacingError}
        exec(compile("class Window:\n" + textwrap.indent(code, "    "), "<scanning-test>", "exec"), namespace)
        window = namespace["Window"]()
        window._closing = False
        window._scan_again = False
        window.scan_busy = False
        published = []
        window.device_detail = SimpleNamespace(set_text=lambda text: None)
        window._scan_done = lambda result: published.append(result)
        window._scan_failed = lambda message: published.append(("error", message))
        return window, callbacks, published

    @requires_gui_modules("cast_discovery.py")
    def test_completed_scan_is_published_before_the_queued_refresh_runs(self):
        window, callbacks, published = self.make_window()
        window.scan_devices()
        self.assertEqual(len(callbacks), 1)
        window.scan_devices()  # same window while first discovery is running
        self.assertEqual(len(callbacks), 1)
        callbacks[0][1]((["stale"], []))
        # #720: a finished snapshot is never hidden behind the queued refresh.
        self.assertEqual(published, [(["stale"], [])])
        self.assertEqual(len(callbacks), 2)
        callbacks[1][1]((["current"], []))
        self.assertEqual(published, [(["stale"], []), (["current"], [])])

    @requires_gui_modules("cast_discovery.py")
    def test_close_drops_scan_callbacks_without_touching_window(self):
        window, callbacks, published = self.make_window()
        window.scan_devices()
        window._closing = True
        callbacks[0][1]((["stale"], []))
        self.assertEqual(published, [])
        self.assertFalse(window.scan_busy)

    @requires_gui_modules("cast_discovery.py")
    def test_failed_earlier_scan_starts_queued_refresh(self):
        window, callbacks, published = self.make_window()
        window.scan_devices()
        window.scan_devices()
        callbacks[0][2]("old scan failed")
        self.assertEqual(published, [])
        self.assertEqual(len(callbacks), 2)
        callbacks[1][1]((["new"], []))
        self.assertEqual(published, [(["new"], [])])

    @requires_gui_modules("cast_discovery.py")
    def test_total_discovery_failure_uses_catalogue_copy_and_code(self):
        def fail(message):
            raise OSError(message)
        window, callbacks, _published = self.make_window(
            cast_scan=lambda: fail("private Cast detail"),
            dlna_discover=lambda: fail("private DLNA detail"),
        )
        window.scan_devices()
        errors.reset_recent()
        with self.assertRaises(UserFacingError) as raised:
            callbacks[0][0]()
        self.assertEqual(raised.exception.code, "discovery.failed")
        self.assertEqual(raised.exception.user_message,
                         errors.CATALOGUE["discovery.failed"].message)
        self.assertNotIn("private Cast detail", raised.exception.user_message)
        self.assertIn("private Cast detail", str(raised.exception))
        recorded = errors.recent()
        self.assertEqual([entry["code"] for entry in recorded],
                         ["discovery.failed", "discovery.failed"])
        self.assertEqual({entry["context"]["protocol"] for entry in recorded},
                         {"cast", "dlna"})
        errors.reset_recent()


if __name__ == "__main__":
    unittest.main()
