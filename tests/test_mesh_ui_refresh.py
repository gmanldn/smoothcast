"""Mesh UI reads must never block the GTK event loop."""
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def test_mesh_ui_refresh_coalesces_worker_and_fences_replacement(monkeypatch):
    pytest.importorskip("gi")
    try:
        import cast_widgets
        import mesh_ui
    except ImportError as exc:
        pytest.skip(str(exc))

    jobs, reads, rendered = [], [], []
    def submit(work, done=None, failed=None, **kwargs):
        jobs.append((work, done, failed))
        assert kwargs["domain"] == "background"
        return True

    monkeypatch.setattr(cast_widgets.Async, "run", submit)
    view = SimpleNamespace(local_id="local", nodes=())
    def read(value):
        reads.append(value)
        return value

    service = SimpleNamespace(view=view,
                              diagnostics=lambda: read({}),
                              warm_start=lambda: read(None),
                              roles=SimpleNamespace(primary=None))
    monkeypatch.setattr(mesh_ui.vm, "build_model", lambda *a, **kw: "model")
    popover = SimpleNamespace(show_profiles=lambda rows: None, show=rendered.append)
    window = SimpleNamespace(_mesh=service, _mesh_ui=popover, _closing=False)

    mesh_ui.refresh(window)
    mesh_ui.refresh(window)
    assert len(jobs) == 1 and not reads
    work, done, _failed = jobs.pop()
    result = work()
    assert len(reads) == 2
    window._mesh = object()
    done(result)
    assert not rendered
    window._mesh = service
    mesh_ui.refresh(window)
    work, done, _failed = jobs.pop()
    done(work())
    assert rendered == ["model"]
    mesh_ui.refresh(window)
    work, done, _failed = jobs.pop()
    window._closing = True
    done(work())
    assert rendered == ["model"]


def test_mesh_ui_refresh_rejection_is_retryable(monkeypatch):
    pytest.importorskip("gi")
    try:
        import cast_widgets
        import mesh_ui
    except ImportError as exc:
        pytest.skip(str(exc))
    calls = []
    def reject(*a, **kw):
        calls.append(1)
        return False
    monkeypatch.setattr(cast_widgets.Async, "run", reject)
    window = SimpleNamespace(_mesh=SimpleNamespace(view=object()),
                             _mesh_ui=object(), _closing=False)
    mesh_ui.refresh(window)
    mesh_ui.refresh(window)
    assert calls == [1, 1] and window._mesh_ui_flight is None
