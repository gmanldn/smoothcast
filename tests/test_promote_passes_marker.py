"""The <version>_PASSES_TESTS marker created when a snapshot fully qualifies (#3697)."""
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts" / "ci"))
import promote_test as pt  # noqa: E402

SHA = "a" * 40


def test_marker_name_accepts_labels_with_or_without_v():
    assert pt.passes_branch("v2.7.1255") == "2.7.1255_PASSES_TESTS"
    assert pt.passes_branch("2.8.0") == "2.8.0_PASSES_TESTS"


@pytest.mark.parametrize("bad", ["2.8", "x", "2.8.0/../x", "2.8.0 -f", ""])
def test_marker_name_refuses_anything_but_x_y_z(bad):
    with pytest.raises(pt.PromoteError):
        pt.passes_branch(bad)


def test_marker_is_created_at_the_qualified_commit_create_only():
    calls = []

    def call(path, method="GET", body=None, **kw):
        calls.append((path, method, body))
        return {"ref": "ok"}

    assert pt.mark_passed("o/r", "v2.8.0", SHA, call) == "created"
    assert calls == [("repos/o/r/git/refs", "POST", {"ref": "refs/heads/2.8.0_PASSES_TESTS", "sha": SHA})]


def test_an_existing_marker_at_the_same_commit_is_idempotent():
    def call(path, method="GET", body=None, **kw):
        return None if method == "POST" else {"object": {"sha": SHA}}

    assert pt.mark_passed("o/r", "2.8.0", SHA, call) == "exists"


def test_an_existing_marker_at_another_commit_is_refused_never_moved():
    seen = []

    def call(path, method="GET", body=None, **kw):
        seen.append(method)
        return None if method == "POST" else {"object": {"sha": "b" * 40}}

    with pytest.raises(pt.PromoteError):
        pt.mark_passed("o/r", "2.8.0", SHA, call)
    assert "PATCH" not in seen and "DELETE" not in seen


def test_promote_marks_only_after_test_fast_forwarded():
    src = (Path(__file__).resolve().parent.parent / "scripts" / "ci" / "promote_test.py").read_text(encoding="utf-8")
    forwarded = src.index('"PATCH", {"sha": sha, "force": False}')
    assert forwarded < src.index("mark_passed(repo, version, sha)")
