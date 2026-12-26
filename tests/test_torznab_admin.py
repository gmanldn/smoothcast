"""Local indexer administration; no live endpoints or real credentials."""
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
import json
import os
import warnings

import pytest

import torznab_admin as admin
from torznab_enrollment import Registry
from torznab_transport import LocalEndpoint


KEY = "x" * 32
NEW_KEY = "y" * 32
IDENTITY = ["jackett", "fixture", "9117"]


def invoke(registry, argv, key=KEY):
    out, err = StringIO(), StringIO()
    def secret():
        if isinstance(key, BaseException):
            raise key
        return key
    code = admin.main(argv, registry=registry, read_key=secret, out=out, err=err)
    assert KEY not in out.getvalue() + err.getvalue()
    assert NEW_KEY not in out.getvalue() + err.getvalue()
    return code, out.getvalue(), err.getvalue()


def test_local_admin_lifecycle_and_redaction(tmp_path):
    reg = Registry(tmp_path / "private" / "endpoints.json")
    assert json.loads(invoke(reg, ["list"])[1]) == []
    code, out, _ = invoke(reg, ["enrol", *IDENTITY])
    assert code == 0 and json.loads(out) == [
        {"service": "jackett", "indexer": "fixture", "port": 9117, "enabled": True}]
    old = LocalEndpoint("jackett", "fixture", 9117, KEY)
    assert reg.still_enrolled(old)
    assert invoke(reg, ["enrol", *IDENTITY], NEW_KEY)[0] == 1
    assert reg.still_enrolled(old)
    assert invoke(reg, ["disable", *IDENTITY])[0] == 0
    assert not reg.still_enrolled(old)
    assert invoke(reg, ["rotate", *IDENTITY], NEW_KEY)[0] == 0
    new = LocalEndpoint("jackett", "fixture", 9117, NEW_KEY)
    assert reg.read()[0].endpoint == new and not reg.active()
    assert invoke(reg, ["enable", *IDENTITY])[0] == 0
    assert reg.active() == (new,)
    assert not reg.still_enrolled(old)
    assert invoke(reg, ["remove", *IDENTITY])[0] == 0
    assert reg.read() == ()


@pytest.mark.parametrize("action", ["rotate", "disable", "enable", "remove"])
def test_missing_identity_does_not_change_existing_entry(tmp_path, action):
    reg = Registry(tmp_path / "private" / "endpoints.json")
    assert invoke(reg, ["enrol", *IDENTITY])[0] == 0
    before = reg.path.read_bytes()
    assert invoke(reg, [action, "prowlarr", "7", "9696"])[0] == 1
    assert reg.path.read_bytes() == before


def test_invalid_key_and_cancel_preserve_existing_record(tmp_path):
    reg = Registry(tmp_path / "private" / "endpoints.json")
    assert invoke(reg, ["enrol", *IDENTITY])[0] == 0
    before = reg.path.read_bytes()
    assert invoke(reg, ["rotate", *IDENTITY], "invalid")[0] == 1
    assert invoke(reg, ["rotate", *IDENTITY], KeyboardInterrupt())[0] == 130
    assert reg.path.read_bytes() == before


def test_key_is_not_accepted_on_command_line_or_echoed(capsys):
    with pytest.raises(SystemExit) as exc:
        admin.main(["enrol", *IDENTITY, KEY])
    assert exc.value.code == 2
    assert KEY not in capsys.readouterr().err


def test_hidden_input_failure_refuses_fallback(tmp_path, monkeypatch):
    reg = Registry(tmp_path / "private" / "endpoints.json")
    def unsafe(_prompt):
        warnings.warn("echo is not supported", admin.GetPassWarning)
        return KEY
    monkeypatch.setattr(admin, "getpass", unsafe)
    assert admin.main(["enrol", *IDENTITY], registry=reg, out=StringIO(), err=StringIO()) == 130
    assert not reg.path.exists()


def test_concurrent_local_enrolments_do_not_overwrite_each_other(tmp_path):
    reg = Registry(tmp_path / "private" / "endpoints.json")
    def add(index):
        return invoke(Registry(reg.path), ["enrol", "prowlarr", str(index), "9696"])[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(add, range(1, 9))) == [0] * 8
    assert {entry.endpoint.indexer for entry in reg.read()} == {str(i) for i in range(1, 9)}


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot replace a file that is open")
def test_a_read_that_overlaps_an_atomic_replace_sees_the_new_file(tmp_path, monkeypatch):
    reg = Registry(tmp_path / "private" / "endpoints.json")
    assert invoke(reg, ["enrol", "prowlarr", "1", "9696"])[0] == 0
    real_open, replaced = os.open, []

    def open_then_replace(path, *args, **kwargs):
        fd = real_open(path, *args, **kwargs)
        if path == reg.path and not replaced:
            replaced.append(True)
            copy = reg.path.with_name("next")
            copy.write_bytes(reg.path.read_bytes())
            copy.chmod(0o600)
            os.replace(copy, reg.path)  # another writer, between our open and fstat
        return fd

    monkeypatch.setattr(os, "open", open_then_replace)
    assert [entry.endpoint.indexer for entry in reg.read()] == ["1"] and replaced
