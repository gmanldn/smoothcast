"""Exact identity and durable manual correction policy; no audio or network."""
import pytest

import lyrics_timing_offsets as ly

RECORDING = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
REVISION = "sha256:" + "c" * 64
NEW_REVISION = "sha256:" + "d" * 64


def test_manual_correction_restart_and_exact_identity(tmp_path):
    path = tmp_path / "manual.json"
    offsets = ly.ManualTimingOffsets(path)
    assert offsets.get(RECORDING, 0, REVISION) is None
    assert offsets.set_manual(RECORDING, 0, REVISION, -0.125)
    assert offsets.set_manual(RECORDING, 1, REVISION, 0.5)
    assert offsets.set_manual(RECORDING, 0, NEW_REVISION, 1.0)
    fresh = ly.ManualTimingOffsets(path)
    assert fresh.get(RECORDING, 0, REVISION) == -0.125
    assert fresh.get(RECORDING, 1, REVISION) == 0.5
    assert fresh.get(RECORDING, 0, NEW_REVISION) == 1.0
    assert fresh.get(OTHER, 0, REVISION) is None
    assert fresh.set_manual(RECORDING, 0, REVISION, 0)
    assert ly.ManualTimingOffsets(path).get(RECORDING, 0, REVISION) == 0.0


@pytest.mark.parametrize("recording,stream,revision,seconds", [
    ("qh:" + "a" * 32, 0, REVISION, 1),
    (RECORDING, True, REVISION, 1),
    (RECORDING, -1, REVISION, 1),
    (RECORDING, 65536, REVISION, 1),
    (RECORDING, 0, "not-a-revision", 1),
    (RECORDING, 0, REVISION, float("nan")),
    (RECORDING, 0, REVISION, float("inf")),
    (RECORDING, 0, REVISION, -5.001),
    (RECORDING, 0, REVISION, 5.001),
    (RECORDING, 0, REVISION, True),
])
def test_manual_correction_rejects_invalid_input(tmp_path, recording, stream, revision, seconds):
    path = tmp_path / "manual.json"
    assert not ly.ManualTimingOffsets(path).set_manual(recording, stream, revision, seconds)
    assert not path.exists()


def test_capacity_refuses_new_entry_but_keeps_existing_edits(tmp_path, monkeypatch):
    monkeypatch.setattr(ly, "MAX_MANUAL_TIMING_OFFSETS", 1)
    offsets = ly.ManualTimingOffsets(tmp_path / "manual.json")
    assert offsets.set_manual(RECORDING, 0, REVISION, -5)
    assert not offsets.set_manual(OTHER, 0, REVISION, 1)
    assert offsets.get(RECORDING, 0, REVISION) == -5
    assert offsets.set_manual(RECORDING, 0, REVISION, 5)
    assert offsets.get(RECORDING, 0, REVISION) == 5


def test_invalid_persisted_record_refuses_overwrite(tmp_path):
    path = tmp_path / "manual.json"
    assert ly.store.Store(path).write({"invalid": 1})
    before = path.read_bytes()
    offsets = ly.ManualTimingOffsets(path)
    assert offsets.get(RECORDING, 0, REVISION) is None
    assert not offsets.set_manual(RECORDING, 0, REVISION, 1)
    assert path.read_bytes() == before


@pytest.mark.parametrize("payload,suffix", [("{broken", ".corrupt"), ('{"_schema":99}', ".future")])
def test_quarantined_data_not_replaced(tmp_path, payload, suffix):
    path = tmp_path / "manual.json"
    path.write_text(payload, encoding="utf-8")
    offsets = ly.ManualTimingOffsets(path)
    assert not offsets.set_manual(RECORDING, 0, REVISION, 1)
    assert path.with_name(path.name + suffix).read_text(encoding="utf-8") == payload
    assert not offsets.set_manual(RECORDING, 0, REVISION, 1)
    assert not path.exists()


def test_oversized_and_failed_write_preserve_existing_record(tmp_path, monkeypatch):
    path = tmp_path / "manual.json"
    offsets = ly.ManualTimingOffsets(path)
    assert offsets.set_manual(RECORDING, 0, REVISION, 1)
    before = path.read_bytes()
    with monkeypatch.context() as patch:
        patch.setattr(ly, "MAX_MANUAL_TIMING_BYTES", 1)
        assert offsets.get(RECORDING, 0, REVISION) is None
        assert not offsets.set_manual(RECORDING, 0, REVISION, 2)
    monkeypatch.setattr(ly.store.Store, "_write_locked", lambda *args, **kwargs: False)
    assert not offsets.set_manual(RECORDING, 0, REVISION, 2)
    assert offsets.get(RECORDING, 0, REVISION) == 1
    assert path.read_bytes() == before
