"""Library indexer and mesh attach without a window (#2007)."""
from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

import portal_library_attach as attach


class _Indexer:
    def __init__(self, busy=None):
        self.busy, self.started, self.folders = busy, False, None

    def start(self):
        self.started = True

    def set_folders(self, folders):
        self.folders = folders

    def search(self, *_a):
        return []


class _Mesh:
    def __init__(self, indexer, busy=None):
        self.indexer, self.started = indexer, False
        self.search_service = SimpleNamespace(search="s", stream="st")
        self.files = "files"

    def start(self):
        self.started = True


class _Replication(tuple):
    """Compares as the former ``(name, indexer)`` pair; also keeps the rendition hook (#5065)."""

    def __new__(cls, name, indexer, rendition):
        self = super().__new__(cls, (name, indexer))
        self.rendition = rendition
        return self


def _fake_modules(monkeypatch):
    index = ModuleType("library_index_v2")
    index.LibraryIndexer = _Indexer
    mesh = ModuleType("mesh_library")
    mesh.MeshLibrary = _Mesh
    repl = ModuleType("library_replication")
    repl.Replication = lambda indexer, rendition=None: _Replication("replication", indexer, rendition)
    for module in (index, mesh, repl):
        monkeypatch.setitem(sys.modules, module.__name__, module)


def test_indexer_mesh_and_search_are_attached_to_the_server(monkeypatch):
    _fake_modules(monkeypatch)
    server = SimpleNamespace(library_replication=None)
    handles = attach.LibraryHandles()
    attach.ensure_indexer({}, server, handles, ["/films"], busy=lambda: False)
    assert handles.indexer.started and handles.indexer.folders == ["/films"]
    assert handles.mesh.started and server.library_search == "s"
    assert server.library_browser is handles.mesh and server.mesh_files == "files"
    assert server.library_replication == ("replication", handles.indexer)
    first = handles.indexer
    attach.ensure_indexer({}, server, handles, ["/more"], busy=lambda: False)
    assert handles.indexer is first and first.folders == ["/more"]


def test_no_folders_means_no_indexer(monkeypatch):
    _fake_modules(monkeypatch)
    handles = attach.LibraryHandles()
    attach.ensure_indexer({}, SimpleNamespace(library_replication=None), handles, [],
                          busy=lambda: False)
    assert handles.indexer is None


def test_optional_indexer_failure_is_tolerated(monkeypatch):
    _fake_modules(monkeypatch)
    monkeypatch.setattr(sys.modules["library_index_v2"], "LibraryIndexer",
                        lambda **kw: (_ for _ in ()).throw(OSError("db")))
    handles = attach.LibraryHandles()
    attach.ensure_indexer({}, None, handles, ["/films"], busy=lambda: False)
    assert handles.indexer is None


def test_peer_rendition_questions_reach_the_servers_local_rendition_service(monkeypatch):
    """#5065: the replication handler asks whatever service the server holds at that moment."""
    _fake_modules(monkeypatch)
    server = SimpleNamespace(library_replication=None)
    attach.ensure_indexer({}, server, attach.LibraryHandles(), ["/films"], busy=lambda: False)
    ask = server.library_replication.rendition
    assert ask("/films/a.mkv", "k") is None  # no local preview service on this server
    asked = []
    server.local_renditions = SimpleNamespace(
        offer=lambda path, key: asked.append((path, key)) or {"key": key})
    assert ask("/films/a.mkv", "k") == {"key": "k"} and asked == [("/films/a.mkv", "k")]
