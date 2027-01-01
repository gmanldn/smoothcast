"""The browser copy converted from a guest's upload goes when the upload does (#10559)."""
import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

import portal_local_preview_http as preview
import portal_local_rendition as worker
from portal_local_rendition_admission import RenditionAdmission
from portal_local_rendition_cache import RenditionCache
from test_guest_upload_tidy import Room, marker
from test_portal_local_rendition_cache import wait_for

LIMIT = 2 * 1024**2


@pytest.fixture
def room(tmp_path, monkeypatch):
    return Room(tmp_path, monkeypatch)


@pytest.fixture
def copies(room, tmp_path):
    """The real rendition cache in tmp_path, joined to the upload folder as the room server does."""
    import portal
    box = SimpleNamespace(directory=tmp_path / "local-renditions", made=0)

    def prepare(source, root, _kind, _generation, **_options):
        box.made += 1
        job = root / f"local-rendition-{box.made}"
        job.mkdir()
        (job / "media.mp4").write_bytes(b"converted " + Path(source).read_bytes())
        return job / "media.mp4"

    def connect():
        def factory():
            admission = RenditionAdmission(box.directory, cache_factory=lambda directory: RenditionCache(
                directory, budget=LIMIT, job_bytes=LIMIT, prepare=prepare))
            box.cache = admission._cache
            return admission
        box.renditions = preview.Renditions(factory)
        server = SimpleNamespace(local_renditions=box.renditions)
        room.uploads.forget_prepared = lambda sources: portal._PortalHTTPServer._forget_prepared(server, sources)

    def convert(path):
        """What a phone that cannot play the file itself asks for."""
        box.renditions.get(create=True)
        args = (path, worker._generation(path), hashlib.sha256(path.read_bytes()).hexdigest(), "video")
        wait_for(box.cache, args, "ready")
        return args

    box.connect, box.convert = connect, convert
    box.films = lambda: sorted(box.directory.glob("*/media.mp4"))
    connect()
    yield box
    box.renditions.close()


def test_the_converted_copy_goes_with_the_upload(room, copies):
    path = room.upload()
    copies.convert(path)
    room.hours(30)
    assert not path.exists() and copies.films() == []
    assert not marker(path).exists()


def test_a_copy_from_before_a_restart_goes_without_a_new_viewer(room, copies):
    path = room.upload()
    copies.convert(path)
    copies.renditions.close()
    room.restart()
    copies.connect()  # nobody has opened a preview since, so the cache is not loaded yet
    room.hours(30)
    assert not path.exists() and copies.films() == []


def test_a_copy_being_read_is_kept_and_still_owed_after_a_restart(room, copies):
    path = room.upload()
    source, generation, digest, kind = copies.convert(path)
    with copies.cache.lease(source, generation, digest, kind) as hit:
        assert hit is not None
        room.hours(30)
        assert not path.exists() and copies.films() and marker(path).exists()
    copies.renditions.close()
    room.restart()
    copies.connect()
    room.hours(1)
    assert copies.films() == [] and not marker(path).exists()


@pytest.mark.parametrize("restarted", [False, True])
def test_a_copy_the_hosts_own_identical_file_also_uses_is_kept(room, copies, tmp_path, restarted):
    own = tmp_path / "library" / "film.mkv"
    own.parent.mkdir()
    path = room.upload()
    own.write_bytes(path.read_bytes())
    copies.convert(path)
    copies.convert(own)
    assert copies.made == 1  # one conversion serves both
    if restarted:
        copies.renditions.close()
        copies.connect()
    room.hours(30)
    assert not path.exists() and copies.films() and own.exists()


def test_other_copies_and_older_ones_of_unknown_origin_are_kept(room, copies):
    guest, host = room.upload("a.mkv"), room.upload("b.mkv", guest=False)
    host.write_bytes(b"xyz")
    copies.convert(host)
    copies.convert(guest)
    copies.cache._entries[next(iter(copies.cache._entries))].source = ""  # written by an older version
    room.hours(30)
    assert not guest.exists() and host.exists() and len(copies.films()) == 1


def test_a_closing_room_leaves_the_copy_owed(room, copies):
    path = room.upload()
    copies.convert(path)
    copies.renditions.close()
    room.hours(30)
    assert copies.films() and marker(path).exists()


def test_the_room_server_gives_its_uploads_the_way_to_forget_converted_copies(room):
    import portal
    server = portal._PortalHTTPServer(("127.0.0.1", 0), "1234", lambda *_args: None, uploads=room.uploads)
    try:
        assert room.uploads.forget_prepared == server._forget_prepared
    finally:
        server.server_close()
