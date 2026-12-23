"""#2100: automated relaunch starts quietly; ordinary launches open the web UI."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import start_minimised  # noqa: E402


def test_flag_spellings():
    assert start_minimised.requested(["--minimised"])
    assert start_minimised.requested(["a.mp3", "--minimized"])
    assert not start_minimised.requested(["a.mp3"])


def test_open_web_ui_prints_url_and_survives_a_broken_browser(capsys):
    import web_launch

    def broken(_url):
        raise RuntimeError("no browser")

    assert web_launch.open_web_ui("http://h/", opener=broken) is False
    assert "http://h/" in capsys.readouterr().err
