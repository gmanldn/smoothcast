"""GTK-free checks that device dispatch does not mix DLNA and Google Cast."""
from __future__ import annotations

import inspect
import unittest
from types import SimpleNamespace
from pathlib import Path

import lifecycle_core
import url_control

from gui_source import main_window_methods_legacy as main_window_methods, requires_gui_modules

METHODS = main_window_methods()


class DlnaGuiContracts(unittest.TestCase):
    @requires_gui_modules("doomed")
    def test_both_discovery_protocols_are_present_and_async(self):
        scan = METHODS["scan_devices"]
        self.assertRegex(scan, r"castctl\.scan\b")
        self.assertRegex(scan, r"dlna\.discover\b")
        self.assertIn("Async.run", scan)
        self.assertIn("task_runtime.shared()", scan)
        # The bounded parallel scan itself moved to the GTK-free core (#2007 7a).
        core = (Path(__file__).resolve().parents[1] / "src" / "device_discovery_core.py").read_text("utf-8")
        self.assertIn('runtime.scope(deadline=31.0)', core)
        self.assertIn('runtime.submit("network", scope', core)
        self.assertIn("scope.cancel()", core)
        self.assertIn("domain=\"discovery\"", core)
        done = METHODS["_scan_done"]
        self.assertIn("self._dlna_by_key", done)
        self.assertIn("DLNA FOUND", done)

    @requires_gui_modules("doomed")
    def test_dlna_targets_identified_without_guessing_from_device_name(self):
        self.assertIn("self._dlna_by_key.get(", METHODS["_dlna_renderer"])
        self.assertIn("dlna.Renderer", METHODS["_dlna_renderer"])
        self.assertIn("renderer.host", METHODS["_device_host"])

    @requires_gui_modules("doomed")
    def test_volume_and_mute_follow_optional_renderer_capability(self):
        refresh = METHODS["_refresh_controls"]
        self.assertIn("self._volume_control_available()", refresh)
        self.assertIn('"supports_rendering_control"', METHODS["_volume_control_available"])
        self.assertIn('self._device().startswith("DLNA · ")', METHODS["_volume_control_available"])
        self.assertIn("control.set_sensitive(has_volume)", refresh)
        volume = METHODS["_commit_volume"]
        mute = METHODS["_on_mute"]
        self.assertIn("self._volume_control_available()", volume)
        self.assertIn("self._volume_control_available()", mute)
        self.assertIn("self._volume_control_available()", METHODS["_nudge_volume"])
        reset = mute.index("button.set_active(castctl.volume_muted")
        self.assertGreater(mute.index("self._apply_volume_icon()", reset), reset)
        self.assertIn("This DLNA receiver does not provide volume control", volume)
        self.assertIn("This DLNA receiver does not provide mute control", mute)

    @requires_gui_modules("doomed")
    def test_transport_actions_never_use_catt_on_dlna(self):
        play = METHODS["toggle_play"]
        self.assertIn("dlna.play(renderer)", play)
        self.assertIn("dlna.pause(renderer)", play)
        self.assertIn("castctl.play(device)", play)
        self.assertIn("castctl.pause(device)", play)
        self.assertIn("dlna.stop(renderer)", METHODS["stop_stream"])
        self.assertIn("dlna.seek(renderer, target)", METHODS["seek_to"])
        self.assertIn("dlna.volume(renderer, value)", METHODS["_commit_volume"])
        self.assertIn("dlna.set_muted(renderer, muted)", METHODS["_on_mute"])

    def test_dlna_session_is_distinct_from_hls_cast(self):
        cast = METHODS["_cast_path"]
        self.assertIn("dlna.Session() if renderer is not None else streamer.Session()", cast)
        self.assertIn("media_type = dlna.negotiate_media_type(renderer)", cast)
        self.assertIn("media_type=media_type", cast)
        self.assertIn("session.start(", cast)
        self.assertIn("local_ip=streamer.host_ip(renderer.host)", cast)
        self.assertIn("session.start_transcode(", cast)
        self.assertIn("session.start_direct(", cast)
        self.assertIn("previous.stop(device, send_stop=previous.mode ==", cast)

    @requires_gui_modules("doomed")
    def test_dlna_receiver_subtitle_toggle_disabled(self):
        self.assertIn("not dlna_active", METHODS["_refresh_controls"])
        self.assertIn("if self._dlna_renderer() is not None:", METHODS["_on_cc_toggled"])

    def test_dlna_session_shutdown_requires_server_cleanup(self):
        # The close ordering moved to the GTK-free lifecycle_core; the window only delegates.
        self.assertIn("lifecycle_core.shutdown(", METHODS["_on_close"])
        core = inspect.getsource(lifecycle_core)
        self.assertIn('session.mode == "dlna"', core)
        self.assertIn("stale.stop(device)", core)
        dlna = SimpleNamespace(mode="dlna")
        self.assertTrue(lifecycle_core.wants_session_stop(dlna, True, lambda: True))

    @requires_gui_modules("remote_url_handoff.py")
    def test_remote_url_does_not_send_catt_command_to_dlna_target(self):
        remote = METHODS["_cast_remote_url"]
        self.assertIn("if self._dlna_renderer() is not None:", remote)
        self.assertLess(remote.index("if self._dlna_renderer() is not None:"),
                        remote.index("self.session = None"))
        # The catt send moved into the GTK-free url_control layer (#3400).
        self.assertIn("url_control.send_remote_url(device, url)", remote)
        self.assertLess(remote.index("if self._dlna_renderer() is not None:"),
                        remote.index("url_control.send_remote_url(device, url)"))
        self.assertIn('castctl.command(device, "cast"', inspect.getsource(url_control.send_remote_url))

    @requires_gui_modules("doomed")
    def test_polling_uses_same_device_state_model(self):
        poll = METHODS["_poll_device"]
        self.assertIn("dlna.info(renderer)", poll)
        self.assertIn("castctl.info(device)", poll)
        self.assertIn("device != self._device()", poll)

if __name__ == "__main__":
    unittest.main()
