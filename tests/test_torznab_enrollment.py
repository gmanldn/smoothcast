"""Private Torznab enrolment lifecycle and storage boundary."""
import json
import os
import stat

import pytest

from torznab_enrollment import Enrollment, MAX_BYTES, MAX_ENDPOINTS, Registry
from torznab_transport import LocalEndpoint

KEY = "x" * 32


def entry(indexer="fixture", *, enabled=True, key=KEY):
    return Enrollment(LocalEndpoint("jackett", indexer, 9117, key), enabled)


def registry(tmp_path):
    return Registry(tmp_path / "private-torznab" / "endpoints.json")


def raw_record(reg, data):
    reg.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    reg.path.write_bytes(data)
    if os.name != "nt":
        reg.path.chmod(0o600)


def test_explicit_enrollment_persists_and_revokes_without_exposing_keys(tmp_path):
    reg = registry(tmp_path)
    first, disabled = entry(), entry("other", enabled=False)
    assert reg.read() == ()
    assert not reg.path.parent.exists()
    reg.replace((first, disabled))
    restored = Registry(reg.path)
    assert restored.read() == (first, disabled)
    assert restored.active() == (first.endpoint,)
    assert restored.still_enrolled(first.endpoint)
    assert not restored.still_enrolled(disabled.endpoint)
    assert KEY not in repr(restored.read())
    assert KEY not in repr(restored.summary())
    assert all("api_key" not in row for row in restored.summary())
    if os.name != "nt":
        assert stat.S_IMODE(reg.path.stat().st_mode) == 0o600
        assert stat.S_IMODE(reg.path.parent.stat().st_mode) == 0o700
    rotated = entry(key="y" * 32)
    restored.replace((rotated,))
    assert not reg.still_enrolled(first.endpoint)
    assert reg.still_enrolled(rotated.endpoint)
    restored.replace(())
    assert reg.active() == ()
    assert not reg.still_enrolled(rotated.endpoint)


@pytest.mark.parametrize("entries", [
    (entry(), entry(key="y" * 32)),
    tuple(entry(str(i)) for i in range(MAX_ENDPOINTS + 1)),
    ({"endpoint": "https://example.invalid", "enabled": True},),
])
def test_invalid_replacement_does_not_overwrite_previous_enrollment(tmp_path, entries):
    reg = registry(tmp_path)
    reg.replace((entry(),))
    before = reg.path.read_bytes()
    with pytest.raises(ValueError):
        reg.replace(entries)
    assert reg.path.read_bytes() == before


@pytest.mark.parametrize("data", [
    b'{"schema":2,"endpoints":[]}',
    b'{"schema":true,"endpoints":[]}',
    b'{"schema":1,"schema":1,"endpoints":[]}',
    b'{"schema":1,"endpoints":[],"unexpected":"secret"}',
    b'not json', b'[' * 1200, b'x' * (MAX_BYTES + 1),
])
def test_invalid_storage_fails_closed_and_cannot_be_overwritten(tmp_path, data):
    reg = registry(tmp_path)
    raw_record(reg, data)
    with pytest.raises(ValueError, match="Invalid Torznab enrollment"):
        reg.active()
    assert not reg.still_enrolled(entry().endpoint)
    with pytest.raises(ValueError):
        reg.replace(())
    assert reg.path.read_bytes() == data


@pytest.mark.parametrize("field,value", [
    ("service", "remote"), ("indexer", "all"), ("port", True),
    ("api_key", "bad"), ("enabled", 1), ("url", "https://example.invalid"),
])
def test_untrusted_record_cannot_grant_endpoint_authority(tmp_path, field, value):
    reg = registry(tmp_path)
    record = {"service": "jackett", "indexer": "fixture", "port": 9117,
              "api_key": KEY, "enabled": True}
    record[field] = value
    raw_record(reg, json.dumps({"schema": 1, "endpoints": [record]}).encode())
    with pytest.raises(ValueError, match="Invalid Torznab enrollment") as exc:
        reg.active()
    assert KEY not in str(exc.value)
    assert not reg.still_enrolled(entry().endpoint)


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode and link contracts")
def test_private_storage_refuses_permissions_and_links(tmp_path):
    reg = registry(tmp_path)
    reg.replace((entry(),))
    reg.path.parent.chmod(0o755)
    assert not reg.still_enrolled(entry().endpoint)
    with pytest.raises(OSError):
        reg.replace(())
    reg.path.parent.chmod(0o700)
    reg.path.chmod(0o644)
    assert not reg.still_enrolled(entry().endpoint)
    with pytest.raises(OSError):
        reg.replace(())
    reg.path.chmod(0o600)
    external = tmp_path / "external.json"
    os.link(reg.path, external)
    assert not reg.still_enrolled(entry().endpoint)
    reg.path.unlink()
    reg.path.symlink_to(external)
    with pytest.raises(OSError):
        reg.replace(())
    assert KEY.encode() in external.read_bytes()


def test_write_failure_does_not_erase_previous_enrollment(tmp_path, monkeypatch):
    import torznab_enrollment as module

    reg = registry(tmp_path)
    reg.replace((entry(),))
    def fail(*_):
        raise OSError(KEY)
    monkeypatch.setattr(module, "write_private_json_atomic", fail)
    with pytest.raises(OSError, match="Could not save Torznab enrollment") as exc:
        reg.replace(())
    assert KEY not in str(exc.value)
    assert reg.active() == (entry().endpoint,)
