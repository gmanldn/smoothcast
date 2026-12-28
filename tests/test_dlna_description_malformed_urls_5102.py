"""A hostile or broken DLNA description must fail as a coded DlnaError, never ValueError (#5102)."""
import pytest

import dlna

LOCATION = "http://192.168.1.5:80/d.xml"
HOST = "192.168.1.5"


def description(control="/ctl", base="http://192.168.1.5:80/"):
    return (
        '<root xmlns="urn:schemas-upnp-org:device-1-0">'
        f"<URLBase>{base}</URLBase><device>"
        "<deviceType>urn:schemas-upnp-org:device:MediaRenderer:1</deviceType>"
        "<friendlyName>TV</friendlyName><serviceList><service>"
        "<serviceType>urn:schemas-upnp-org:service:AVTransport:1</serviceType>"
        f"<controlURL>{control}</controlURL></service></serviceList></device></root>"
    ).encode()


def test_well_formed_description_still_parses():
    assert dlna.parse_renderer(description(), LOCATION, HOST).transport_url.endswith("/ctl")


@pytest.mark.parametrize("control", ["http://[::1", "//[bad/ctl", "http://[fe80::1/x"])
def test_malformed_control_url_is_a_coded_dlna_error(control):
    with pytest.raises(dlna.DlnaError) as caught:
        dlna.parse_renderer(description(control=control), LOCATION, HOST)
    assert getattr(caught.value, "code", None) == "dlna.renderer_malformed"


def test_malformed_url_base_is_a_coded_dlna_error():
    with pytest.raises(dlna.DlnaError):
        dlna.parse_renderer(description(base="http://[::1"), LOCATION, HOST)
