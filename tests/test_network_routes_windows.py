import subprocess

import network_routes as nr


def fake(stdout="", code=0, seen=None):
    def run(cmd, **kw):
        if seen is not None:
            seen.append(cmd)
        return subprocess.CompletedProcess(cmd, code, stdout, "")
    return run


def test_windows_interface_alias_with_spaces_and_parens():
    seen = []
    name = nr.interface_name("192.168.1.9", "192.168.1.20", os_name="Windows",
                             run=fake("vEthernet (Default Switch)\r\n", seen=seen))
    assert name == "vEthernet (Default Switch)"
    assert seen[0][0] == "powershell.exe" and "'192.168.1.20'" in seen[0][-1]


def test_windows_rejects_injection_and_junk_output():
    seen = []
    assert nr.interface_name("h", "1.2.3.4'; calc #", os_name="Windows", run=fake("x", seen=seen)) is None
    assert seen == []
    for out in ("", "a;b", "x" * 80, "name`whoami`"):
        assert nr.interface_name("h", "192.168.1.20", os_name="Windows", run=fake(out)) is None


def test_windows_failure_and_missing_powershell_are_quiet():
    assert nr.interface_name("h", "192.168.1.20", os_name="Windows", run=fake("Ethernet", code=1)) is None

    def boom(*a, **k):
        raise FileNotFoundError

    assert nr.interface_name("h", "192.168.1.20", os_name="Windows", run=boom) is None


def test_other_platforms_unchanged():
    assert nr.interface_name("h", "192.168.1.20", os_name="Plan9", run=fake("x")) is None


def test_windows_ipv6_global_source_uses_ipv6_family():
    seen = []
    name = nr.interface_name("2001:db8::9", "2001:db8::20", os_name="Windows",
                             run=fake("Ethernet\r\n", seen=seen))
    assert name == "Ethernet"
    assert "-AddressFamily IPv6" in seen[0][-1] and "'2001:db8::20'" in seen[0][-1]


def test_windows_rejects_link_local_zone_and_injected_ipv6_source():
    seen = []
    for source in ("fe80::1", "fe80::1%12", "2001:db8::1'; calc #", "::1", "[2001:db8::1]"):
        assert nr.interface_name("h", source, os_name="Windows", run=fake("x", seen=seen)) is None
    assert seen == []
