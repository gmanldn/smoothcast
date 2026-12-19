"""No hard-coded receiver (issue #239): nothing is commanded until one is chosen."""
from __future__ import annotations

from pathlib import Path
import sys
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
import castctl
import config_control
import streamer


def test_default_device_is_empty_and_survives_config_loading():
    import config_defaults
    import config_persistence

    assert castctl.DEFAULT_DEVICE == ""
    assert config_defaults.DEFAULTS["device"] == ""
    defaults = config_defaults.DEFAULTS
    for raw in ({}, {"device": ""}, {"device": "   "}):
        assert config_control.sanitise_config(raw, defaults)["device"] == ""
    kept = config_control.sanitise_config({"device": "Kitchen"}, defaults)
    assert kept["device"] == "Kitchen"

    assert config_persistence.load_config(ROOT / "missing-test-config.json", defaults)["device"] == ""


@pytest.mark.parametrize("blank", ["", "  "])
def test_castctl_never_spawns_catt_for_a_blank_device(blank):
    with mock.patch.object(castctl, "_run") as run:
        assert castctl.command(blank, "play") == (False, castctl.NO_DEVICE_MESSAGE)
        assert castctl.pause(blank) == (False, castctl.NO_DEVICE_MESSAGE)
        assert castctl.info(blank) is None
    run.assert_not_called()


@pytest.mark.parametrize("starter", ["start_transcode", "start_direct"])
def test_streamer_rejects_a_blank_device_before_any_process(starter):
    session = streamer.Session()
    kwargs = dict(device=" ", subs_file=None, title="t")
    if starter == "start_transcode":
        kwargs.update(quality="auto", audio_profile="original", burn_subs=False)
    else:
        kwargs.update(subs_disabled=False)
    with mock.patch("subprocess.Popen") as popen, pytest.raises(streamer.StreamError):
        if starter == "start_direct":
            session.start_direct(mock.Mock(), **kwargs)
        else:
            session.start_transcode(mock.Mock(), 0.0, **kwargs)
    popen.assert_not_called()


def _directory(devices=()):
    """A windowless receiver directory over an injected scan: no LAN, nothing saved yet."""
    import cast_contract
    import headless_discovery
    import headless_owner

    cfg = {"device": "", "device_uuid": ""}
    saved, ports = [], []

    class Port:
        def __init__(self, address):
            self.name = address
            ports.append(self)

        def close(self):
            pass

    owner = headless_owner.HeadlessOwner()
    directory = headless_discovery.ReceiverDirectory(
        owner, cfg, lambda current: saved.append(dict(current)),
        scan_source=lambda: (list(devices), []), port_factory=Port,
        run=lambda work, done, failed, domain="": done(work()))
    return directory, owner, cfg, saved, ports, cast_contract


def test_first_run_scan_lists_receivers_but_selects_and_saves_nothing_until_the_user_picks():
    import cast_contract
    kitchen = cast_contract.Device("Kitchen", "192.168.1.20", 8009, "Chromecast", "Google", "uuid-a")
    directory, owner, cfg, saved, ports, _ = _directory([kitchen])
    directory.refresh()
    assert cfg["device"] == "" and saved == [] and ports == []
    assert owner.snapshot()["receiver"] in ("", None)  # nothing is commanded
    assert [(row["name"], row["selected"]) for row in directory.rows()] == [("Kitchen", False)]
    directory.select(directory.rows()[0]["id"])  # the user picks Kitchen
    assert cfg["device"] == "Kitchen" and saved[-1]["device"] == "Kitchen"
    assert [port.name for port in ports] == ["192.168.1.20:8009"]


def test_first_run_with_no_receivers_reports_none_and_commands_nothing():
    directory, owner, cfg, saved, ports, _ = _directory([])
    directory.refresh()
    assert directory.rows() == [] and directory.view()["receivers"] == []
    assert cfg["device"] == "" and saved == [] and ports == []
    assert owner.snapshot()["receiver"] in ("", None)


def test_select_index_adds_saved_device_and_uses_a_placeholder_when_unset():
    import cast_targets
    names = ["B", "C"]
    assert cast_targets.select_index(names, "A") == 0 and names == ["A", "B", "C"]
    assert cast_targets.select_index(names, "C") == 2
    unset = ["B"]
    assert cast_targets.select_index(unset, "") == 0 and unset == [cast_targets.CHOOSE_RECEIVER, "B"]
