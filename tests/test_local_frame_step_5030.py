"""Local frame-step (#5030): static contract; never touches a receiver."""
import re

import portal_local_preview as local


def test_frame_step_buttons_are_local_accessible_and_start_disabled():
    for ident, label in (("localPreviewFramePrev", "Local frame back"), ("localPreviewFrameNext", "Local frame forward")):
        tag = re.search(r'<button id="%s"[^>]*>' % ident, local.HTML).group(0)
        assert 'type="button"' in tag and "disabled" in tag and 'aria-label="%s"' % label in tag


def test_frame_step_is_video_only_paused_and_bounded_without_receiver_calls():
    body = local.SCRIPT.split("function stepFrame", 1)[1].split("framePrev.addEventListener", 1)[0]
    assert 'source?.kind!=="video"' in body and "video.pause()" in body and "seekLocal(" in body
    assert "fetch(" not in body and "/api/" not in body
    assert 'key==="," || key==="."'.replace(" ", "") in local.SCRIPT.replace(" ", "")
