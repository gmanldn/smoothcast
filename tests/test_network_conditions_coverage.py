"""Deterministic coverage for network_conditions (#2093): fake psutil, tmp /proc files, injected clock."""
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import network_conditions as nc

WIRELESS = ("Inter-| sta-|   Quality        |   Discarded packets\n"
            " face | tus | link level noise |  nwid\n"
            " wlan0: 0000   35.  -60.  -256        0\n"
            " wlp3: 0000   bad.  -60.  -256        0\n"
            " wlx9: 0000\n")
ARP = ("IP address HW type Flags HW address Mask Device\n"
       "10.0.0.2 0x1 0x2 aa:bb:cc:dd:ee:ff * eth0\n"
       "10.0.0.3 0x1 0x0 00:00:00:00:00:00 * eth0\n"
       "10.0.0.4 0x1 0x2 aa:bb:cc:dd:ee:01 * wlan0\n"
       "short line\n")


class Clock:
    def __init__(self, t=100.0):
        self.t = t

    def __call__(self):
        return self.t


class FakePsutil:
    def __init__(self, name="eth0", address="10.0.0.9", netmask="255.255.255.0", isup=True, speed=1000):
        self.name, self.address, self.netmask = name, address, netmask
        self.stats = {name: NS(isup=isup, speed=speed)}
        self.counters = {name: self.counter()}
        self.addr_calls = 0
        self.raise_addrs = self.raise_stats = self.raise_io = False

    @staticmethod
    def counter(recv=0, sent=0, errin=0, errout=0, dropin=0, dropout=0):
        return NS(bytes_recv=recv, bytes_sent=sent, errin=errin, errout=errout, dropin=dropin, dropout=dropout)

    def net_if_addrs(self):
        self.addr_calls += 1
        if self.raise_addrs:
            raise OSError("no")
        return {"lo": [NS(address="127.0.0.1", netmask="255.0.0.0")],
                self.name: [NS(address=self.address, netmask=self.netmask)]}

    def net_if_stats(self):
        if self.raise_stats:
            raise RuntimeError("no")
        return self.stats

    def net_io_counters(self, pernic=True):
        if self.raise_io:
            raise OSError("no")
        return self.counters


@pytest.fixture
def files(tmp_path):
    w, a = tmp_path / "wireless", tmp_path / "arp"
    w.write_text(WIRELESS)
    a.write_text(ARP)
    return w, a


def make(ps, files, clock=None):
    return nc.Sampler(psutil=ps, clock=clock or Clock(), wireless=files[0], arp=files[1])


def test_load_psutil_missing_returns_none(monkeypatch):
    monkeypatch.setitem(sys.modules, "psutil", None)  # makes `import psutil` raise ImportError
    assert nc._load_psutil() is None


@pytest.mark.parametrize("raises,expected", [(False, ("eth0", "255.255.255.0")), (True, None)])
def test_interface_for_found_and_error(raises, expected):
    ps = FakePsutil()
    ps.raise_addrs = raises
    assert nc._interface_for(ps, "10.0.0.9") == expected


def test_interface_for_unknown_address_and_blank_netmask():
    ps = FakePsutil(netmask=None)
    assert nc._interface_for(ps, "1.2.3.4") is None
    assert nc._interface_for(ps, "10.0.0.9") == ("eth0", "")


def test_wifi_signal_parsing(files):
    w = files[0]
    assert nc._wifi_signal("wlan0", w) == {"quality_percent": 50, "level_dbm": -60}
    assert nc._wifi_signal("wlp3", w) is None        # non-numeric quality
    assert nc._wifi_signal("wlx9", w) is None        # truncated row
    assert nc._wifi_signal("eth0", w) is None        # interface not listed
    assert nc._wifi_signal("wlan0", w.parent / "missing") is None


@pytest.mark.parametrize("quality,level,pct,dbm", [("200.", "-30.", 100, -30), ("0.", "10.", 0, None), ("-5.", "-256.", 0, -256)])
def test_wifi_signal_clamps_and_positive_level_unknown(tmp_path, quality, level, pct, dbm):
    p = tmp_path / "w"
    p.write_text(f"h1\nh2\n wl0: 0000 {quality} {level} -256\n")
    assert nc._wifi_signal("wl0", p) == {"quality_percent": pct, "level_dbm": dbm}


def test_neighbours_counts_only_resolved_rows_for_interface(files):
    assert nc._neighbours("eth0", files[1]) == 1
    assert nc._neighbours("wlan0", files[1]) == 1
    assert nc._neighbours("wwan0", files[1]) == 0
    assert nc._neighbours("eth0", files[1].parent / "missing") is None


@pytest.mark.parametrize("name,wifi,kind", [
    ("eth0", None, "wired"), ("enp3s0", None, "wired"), ("Ethernet 2", None, "wired"),
    ("wlan0", None, "wifi"), ("Wi-Fi", None, "wifi"), ("ath0", None, "wifi"),
    ("tun0", {"quality_percent": 1}, "wifi"), ("tun0", None, "unknown"), ("docker0", None, "unknown")])
def test_kind(name, wifi, kind):
    assert nc._kind(name, wifi) == kind


@pytest.mark.parametrize("inputs,text", [
    ({"up": False}, "The network link is down."),
    ({}, "No problems reported by this computer's network link."),
    ({"wifi": {"quality_percent": 70}}, "Wi-Fi signal is strong."),
    ({"wifi": {"quality_percent": 69}}, "Wi-Fi signal is fair."),
    ({"wifi": {"quality_percent": 40}}, "Wi-Fi signal is fair."),
    ({"wifi": {"quality_percent": 39}}, "Wi-Fi signal is weak; video may stutter."),
    ({"wifi": {"quality_percent": None}}, "No problems reported by this computer's network link."),
    ({"errors_per_s": 1}, "The link is reporting errors or dropped packets."),
    ({"errors_per_s": 0.99}, "No problems reported by this computer's network link."),
    ({"errors_per_s": "many"}, "No problems reported by this computer's network link."),
    ({"speed_mbps": 10}, "The link negotiated only 10 Mb/s."),
    ({"speed_mbps": 100}, "No problems reported by this computer's network link."),
    ({"speed_mbps": 0}, "No problems reported by this computer's network link."),
    ({"speed_mbps": 10.5}, "No problems reported by this computer's network link."),
    ({"wifi": {"quality_percent": 10}, "errors_per_s": 5, "speed_mbps": 54},
     "Wi-Fi signal is weak; video may stutter; the link is reporting errors or dropped packets; the link negotiated only 54 Mb/s."),
])
def test_describe(inputs, text):
    assert nc.describe(inputs) == text


def test_sampler_without_psutil_or_unknown_address_reports_unavailable(files):
    r = make(FakePsutil(), files).sample("192.168.9.9")
    assert r["available"] is False and r["interface"] is None and r["kind"] == "unknown"
    assert "did not report details" in r["summary"]
    nc_none = nc.Sampler(psutil=None, wireless=files[0], arp=files[1])
    nc_none._psutil = None
    assert nc_none.sample("10.0.0.9")["available"] is False


def test_sampler_first_sample_has_no_rates(files):
    r = make(FakePsutil(), files).sample("10.0.0.9")
    assert r["available"] and r["interface"] == "eth0" and r["kind"] == "wired"
    assert r["network"] == "10.0.0.0/24" and r["up"] is True and r["speed_mbps"] == 1000
    assert r["rx_bps"] is None and r["errors_per_s"] is None and r["neighbours"] == 1
    assert r["summary"] == "No problems reported by this computer's network link."


def test_sampler_rates_between_samples_and_cache(files):
    ps, clock = FakePsutil(), Clock()
    s = make(ps, files, clock)
    first = s.sample("10.0.0.9")
    first["rx_bps"] = "mutated"                      # callers get copies
    clock.t += 0.5                                   # inside MIN_SAMPLE_GAP: cached, no re-read
    ps.counters["eth0"] = ps.counter(recv=10_000)
    cached = s.sample("10.0.0.9")
    assert cached["rx_bps"] is None and ps.addr_calls == 1
    clock.t += 1.0                                   # 1.5 s after the first read
    ps.counters["eth0"] = ps.counter(recv=1500, sent=3000, errin=3)
    r = s.sample("10.0.0.9")
    assert r["rx_bps"] == 8000 and r["tx_bps"] == 16000 and r["errors_per_s"] == 2.0
    assert "reporting errors" in r["summary"]
    assert ps.addr_calls == 2


def test_sampler_address_change_bypasses_cache(files):
    ps = FakePsutil()
    s = make(ps, files)
    s.sample("10.0.0.9")
    assert s.sample("10.0.0.99")["available"] is False
    assert ps.addr_calls == 2


def test_sampler_counter_reset_and_too_close_samples(files):
    ps, clock = FakePsutil(), Clock()
    s = make(ps, files, clock)
    ps.counters["eth0"] = ps.counter(recv=5000, sent=5000, errin=9)
    s.sample("10.0.0.9")
    clock.t += 2
    ps.counters["eth0"] = ps.counter(recv=10, sent=10)   # interface restarted: everything went backwards
    r = s.sample("10.0.0.9")
    assert r["rx_bps"] is None and r["tx_bps"] is None and r["errors_per_s"] is None
    clock.t += 1.0
    ps.counters["eth0"] = ps.counter(recv=10 + 125, sent=10)
    assert s.sample("10.0.0.9")["rx_bps"] == 1000        # baseline moved to the reset counters


def test_sampler_sample_gap_below_point_two_skips_rates(files, monkeypatch):
    monkeypatch.setattr(nc, "MIN_SAMPLE_GAP", 0.0)
    ps, clock = FakePsutil(), Clock()
    s = make(ps, files, clock)
    s.sample("10.0.0.9")
    clock.t += 0.1
    ps.counters["eth0"] = ps.counter(recv=1000)
    assert s.sample("10.0.0.9")["rx_bps"] is None


def test_sampler_switching_interface_discards_previous_counters(files, monkeypatch):
    monkeypatch.setattr(nc, "MIN_SAMPLE_GAP", 0.0)
    ps, clock = FakePsutil(), Clock()
    s = make(ps, files, clock)
    s.sample("10.0.0.9")
    ps2 = FakePsutil(name="wlan0")
    s._psutil = ps2
    clock.t += 5
    r = s.sample("10.0.0.9")
    assert r["interface"] == "wlan0" and r["rx_bps"] is None and r["kind"] == "wifi"
    assert r["wifi"] == {"quality_percent": 50, "level_dbm": -60}


def test_sampler_psutil_failures_degrade_to_none(files):
    ps = FakePsutil(netmask="not-a-mask", speed=-1)
    ps.raise_stats = ps.raise_io = True
    r = make(ps, files).sample("10.0.0.9")
    assert r["available"] and r["network"] is None
    assert r["up"] is None and r["speed_mbps"] is None and r["rx_bps"] is None


def test_sampler_missing_stats_entry_and_down_link(files):
    ps = FakePsutil(isup=False, speed=0)
    r = make(ps, files).sample("10.0.0.9")
    assert r["up"] is False and r["speed_mbps"] is None and r["summary"] == "The network link is down."
    ps.stats = {}
    ps.counters = {}
    r = make(ps, files).sample("10.0.0.9")
    assert r["up"] is None and r["rx_bps"] is None
