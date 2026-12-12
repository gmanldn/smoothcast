"""note() and user_facing() edges for cast_failure_code: the observed catalogue code, the
recorded context, the never-raises guarantee and the typed projection."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import cast_failure_code as cfc  # noqa: E402
import errors  # noqa: E402
from async_jobs import UserFacingError  # noqa: E402


def test_note_returns_and_records_the_catalogue_code_for_the_text():
    errors.reset_recent()
    assert cfc.note("The receiver is offline") == "cast.receiver_offline"
    assert cfc.note("something odd") == cfc.FALLBACK == "cast.command_failed"
    assert cfc.note(None) == cfc.note(5) == cfc.FALLBACK
    got = errors.recent()
    assert [row["code"] for row in got[:2]] == ["cast.receiver_offline", "cast.command_failed"]
    assert all(row["context"] == {"stage": "cast"} for row in got)
    assert "something odd" not in repr(got)
    errors.reset_recent()


def test_note_never_raises_whatever_the_observation_does(monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("diagnostics broke")

    monkeypatch.setattr(errors, "record", boom)
    assert cfc.note("offline") == cfc.FALLBACK
    monkeypatch.undo()
    import cast_recovery
    monkeypatch.setattr(cast_recovery, "classify_message", boom)
    assert cfc.note("offline") == cfc.FALLBACK


def test_user_facing_keeps_the_original_for_missing_odd_or_unknown_codes():
    for code in (None, 5, ["x"], "not.a.code", b"cast.command_failed"):
        exc = RuntimeError("raw")
        exc.code = code
        assert cfc.user_facing(exc) is exc
    plain = RuntimeError("raw")
    assert cfc.user_facing(plain) is plain


def test_user_facing_projects_a_catalogued_code_with_reviewed_copy_and_private_detail():
    exc = RuntimeError("raw encoder tail")
    exc.code = "cast.receiver_offline"
    got = cfc.user_facing(exc)
    assert isinstance(got, UserFacingError) and got.code == "cast.receiver_offline"
    assert got.user_message == errors.CATALOGUE["cast.receiver_offline"].message
    assert "raw encoder tail" in str(got) and "raw encoder tail" not in got.user_message
