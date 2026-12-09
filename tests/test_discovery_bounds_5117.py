"""Bound discovery work and report changed endpoint evidence without networking."""
from types import SimpleNamespace

import mesh_discovery as discovery


def cast(**kwargs):
    values = dict(uuid="receiver", host="127.0.0.1", port=8009, name="TV", model="A")
    values.update(kwargs)
    return SimpleNamespace(**values)


def dlna(**kwargs):
    values = dict(location="http://127.0.0.1:8000/desc", host="127.0.0.1", name="TV", model="A")
    values.update(kwargs)
    return SimpleNamespace(**values)


def test_scan_iterators_are_not_consumed_beyond_budget():
    def bounded(factory):
        for n in range(discovery._MAX):
            yield factory(n)
        raise AssertionError("scan read beyond limit")

    adapter = discovery.DiscoveryAdapter()
    assert adapter.update(bounded(lambda n: cast(uuid=str(n))),
                          bounded(lambda n: dlna(location=f"http://127.0.0.1:8000/{n}")))
    assert len(adapter.snapshot()) == 2 * discovery._MAX


def test_cast_endpoint_and_model_changes_notify_observer():
    adapter = discovery.DiscoveryAdapter()
    assert adapter.update([cast()], [])
    assert not adapter.update([cast()], [])
    assert adapter.update([cast(host="127.0.0.2")], [])
    assert adapter.snapshot()[0].probe == ("127.0.0.2", 8009)
    assert adapter.update([cast(host="127.0.0.2", port=8010)], [])
    assert adapter.update([cast(host="127.0.0.2", port=8010, model="B")], [])
    assert not adapter.update([cast(host="127.0.0.2", port=8010, model="B")], [])


def test_dlna_host_change_and_invalid_cast_port():
    adapter = discovery.DiscoveryAdapter()
    assert adapter.update([], [dlna()])
    assert adapter.update([], [dlna(host="127.0.0.2")])
    assert adapter.snapshot()[0].probe == ("127.0.0.2", 8000)
    assert adapter.update([cast(port="invalid")], [])
    assert next(item for item in adapter.snapshot() if item.kind == "cast").probe is None
