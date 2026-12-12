"""A failed promote must not leave scratch files in the new folder (#6319)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import legacy_migrate  # noqa: E402
import store  # noqa: E402


def _tree(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    (old / "a.json").write_text("A")
    return old, new


def test_failed_promote_leaves_no_scratch_and_no_marker(tmp_path, monkeypatch):
    old, new = _tree(tmp_path)

    def full(src, dst, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(store, "promote_file", full)
    assert legacy_migrate.migrate(old, new) == []
    assert [p.name for p in new.rglob("*")] == []


def test_failed_copy_leaves_no_scratch(tmp_path, monkeypatch):
    old, new = _tree(tmp_path)

    def denied(src, dst, **kwargs):
        raise OSError(13, "denied")

    monkeypatch.setattr(legacy_migrate.shutil, "copy2", denied)
    assert legacy_migrate.migrate(old, new) == []
    assert [p.name for p in new.rglob("*")] == []


def test_retry_after_failed_promote_copies_the_file(tmp_path, monkeypatch):
    old, new = _tree(tmp_path)
    monkeypatch.setattr(store, "promote_file", lambda *a, **k: (_ for _ in ()).throw(OSError(5, "io")))
    legacy_migrate.migrate(old, new)
    monkeypatch.undo()
    assert legacy_migrate.migrate(old, new) == ["a.json"]
    assert (new / "a.json").read_text() == "A"
    assert sorted(p.name for p in new.iterdir()) == [".migrated-from-legacy", "a.json"]
