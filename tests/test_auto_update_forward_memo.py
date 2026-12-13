"""Exact-commit ancestry is immutable: prove it once per process (#6947)."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "setup"))
import auto_update as A  # noqa: E402
import managed_fetch  # noqa: E402

OLD, NEW = "a" * 40, "b" * 40


def _api(monkeypatch, answer, calls):
    monkeypatch.setattr(A, "_cache_forward", lambda *a, **k: False)
    monkeypatch.setattr(A, "_FORWARD_PROVEN", set())

    def fake(old, new):
        calls.append((old, new))
        return answer
    monkeypatch.setattr(managed_fetch, "is_forward", fake)


def test_a_proven_pair_is_not_proven_again(monkeypatch, tmp_path):
    calls = []
    _api(monkeypatch, True, calls)
    assert [A._archive_forward(tmp_path, OLD, NEW, run=None) for _ in range(3)] == [True] * 3
    assert calls == [(OLD, NEW)]


def test_a_refusal_is_never_remembered(monkeypatch, tmp_path):
    calls = []
    _api(monkeypatch, False, calls)
    monkeypatch.setattr(A, "_sync_cache", lambda *a, **k: (_ for _ in ()).throw(A.StageError("x")))
    assert [A._archive_forward(tmp_path, OLD, NEW, run=None) for _ in range(2)] == [False, False]
    assert len(calls) == 2


def test_a_different_pair_is_proven_separately_and_the_memo_is_bounded(monkeypatch, tmp_path):
    calls = []
    _api(monkeypatch, True, calls)
    A._archive_forward(tmp_path, OLD, NEW, run=None)
    A._archive_forward(tmp_path, OLD, "c" * 40, run=None)
    assert len(calls) == 2
    for i in range(A._FORWARD_PROVEN_MAX + 5):
        A._archive_forward(tmp_path, OLD, f"{i:040x}", run=None)
    assert len(A._FORWARD_PROVEN) <= A._FORWARD_PROVEN_MAX
