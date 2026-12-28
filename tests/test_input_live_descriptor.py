from src.input_live_descriptor import describe_live_input


def test_rtsp_defaults_tcp_port():
    r = describe_live_input("rtsp://cam.example/stream", ["93.184.216.34"])
    assert r.ok and r.descriptor.port == 554 and r.descriptor.transport == "tcp"


def test_rtsp_transport_override_and_prefer():
    r = describe_live_input("rtsp://93.184.216.34/s?transport=udp")
    assert r.descriptor.transport == "udp" and r.descriptor.low_latency
    r = describe_live_input("rtsp://93.184.216.34/s", prefer_tcp=False)
    assert r.descriptor.transport == "udp"


def test_udp_multicast():
    r = describe_live_input("udp://239.1.1.1:5004")
    assert r.ok and r.descriptor.multicast and r.descriptor.transport == "udp"


def test_rtp_requires_port_and_rejects_tcp():
    assert not describe_live_input("rtp://239.1.1.1").ok
    assert not describe_live_input("rtp://239.1.1.1:5004?transport=tcp").ok


def test_policy_denials_propagate():
    assert not describe_live_input("rtsp://127.0.0.1/s").ok
    assert not describe_live_input("rtsp://10.0.0.5/s").ok
    assert describe_live_input("rtsp://10.0.0.5/s", allow_private=True).ok
    assert not describe_live_input("rtsp://u:p@93.184.216.34/s").ok
    assert not describe_live_input("rtsp://cam.example/s").ok


def test_non_live_and_bad_input():
    assert not describe_live_input("http://93.184.216.34/").ok
    assert not describe_live_input("").ok
    assert not describe_live_input("rtsp://93.184.216.34/s?transport=sctp").ok
