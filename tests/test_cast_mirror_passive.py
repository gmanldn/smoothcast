"""Compatibility status observation must never implicitly launch a Cast app."""
from types import SimpleNamespace
import time

import pytest
import castctl


@pytest.mark.parametrize("namespace_present", [True, False])
@pytest.mark.parametrize("disappears", [True, False])
def test_status_mirror_never_uses_launch_capable_controller(namespace_present, disappears):
    namespace = "urn:x-cast:com.google.cast.media"
    messages = []
    status = SimpleNamespace(media_session_id=None)
    class Socket:
        reads = 0

        @property
        def app_namespaces(self):
            self.reads += 1
            return [namespace] if namespace_present and (not disappears or self.reads == 1) else []

        def send_app_message(self, channel, message):
            messages.append((channel, message))
            status.media_session_id = 1

    def forbidden():
        pytest.fail("passive observation called launch-capable update_status")

    receiver = SimpleNamespace(
        wait=lambda **kwargs: None,
        status=SimpleNamespace(app_id="external"),
        socket_client=Socket(),
        media_controller=SimpleNamespace(status=status, update_status=forbidden))
    castctl._StatusMirror._observe(receiver, time.monotonic() - 1, reused=False)
    assert messages == ([(namespace, {"type": "GET_STATUS"})]
                        if namespace_present and not disappears else [])
