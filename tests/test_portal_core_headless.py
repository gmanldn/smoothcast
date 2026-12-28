"""portal_host_core / portal_room_core run on a plain host object with gi blocked (#2007, #3070)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

SRC = Path(__file__).resolve().parents[1] / "src"


def test_cores_import_with_gi_blocked_and_never_load_gi():
    code = (
        "import importlib.abc, sys\n"
        "class Block(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, name, path, target=None):\n"
        "        if name.split('.')[0] in ('gi', 'cast_widgets', 'gi_lazy'):\n"
        "            raise ImportError('blocked ' + name)\n"
        "sys.meta_path.insert(0, Block())\n"
        f"sys.path.insert(0, {str(SRC)!r})\n"
        "import portal_host_core, portal_room_core\n"
        "assert 'gi' not in sys.modules\n")
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_guest_roster_and_selection_keep_the_chosen_guest():
    import portal_host_core as core

    view = core.guest_roster([{"id": "a", "name": "Ann"}, {"id": "b", "online": False},
                              {"name": "no id"}, "junk"])
    assert view.ids == ("a", "b") and view.roster == (("a", "Ann"), ("b", "Guest"))
    assert view.online_names == ("Ann",)
    assert core.roster_selection(("a", "b"), ("b",), "b") == 1
    assert core.roster_selection(("a",), ("b",), "b") is None   # departed guest: no silent reselect
    assert core.roster_selection(("a",), (), None) == 0
    assert core.roster_selection((), (), None) is None


def test_revoke_and_end_access_report_outcomes_without_widgets():
    import portal_host_core as core

    calls = []
    portal = SimpleNamespace(revoke_guest=lambda gid: calls.append(gid) or gid == "a",
                             end_guest_access=lambda: "1234")
    host = SimpleNamespace(_portal=portal, portal_guest_ids=("a", "b"))
    assert core.revoke_selected_guest(host, 0) == "revoked"
    assert core.revoke_selected_guest(host, 1) == "already_left"
    assert core.revoke_selected_guest(host, 2) == "no_selection"
    assert core.revoke_selected_guest(host, None) == "no_selection"
    assert core.revoke_selected_guest(SimpleNamespace(_portal=None), 0) == "no_selection"
    assert calls == ["a", "b"]
    assert core.end_guest_access(host) == "1234" and host.portal_guest_ids == ()
    assert core.end_guest_access(SimpleNamespace(_portal=None)) is None


def test_activity_view_summarises_room_and_screens():
    import portal_host_core as core

    room = {"name": "Den", "participants": [{"name": n} for n in "ABCDEF"]}
    screens = [{"name": "TV", "state": "idle", "ready": True}, {"name": "X", "ready": False}]
    view = core.activity_view(([], room, screens, [{"id": "p"}], True))
    assert view.text.startswith("Den · In room: A, B, C, D, +2 more · ")
    assert view.text.endswith(" · Screens: TV (idle)")
    assert view.peers == [{"id": "p"}] and view.available is True
    assert core.activity_view(([], {}, [], [], False)).text.startswith("Your room · No guests connected")


def test_collect_activity_tolerates_a_bare_portal():
    import portal_host_core as core

    assert core.collect_activity(SimpleNamespace()) == ([], {}, [], [], False)


def test_stop_house_services_is_idempotent():
    import portal_host_core as core

    stopped = []
    host = SimpleNamespace(_mesh_library=SimpleNamespace(stop=lambda: stopped.append("mesh")),
                           _library_indexer=SimpleNamespace(stop=lambda t: stopped.append(("idx", t))))
    core.stop_house_services(host, keep_fingerprint=True)
    core.stop_house_services(host, keep_fingerprint=True)
    assert stopped == ["mesh", ("idx", 0.3)]
    assert host._mesh_library is None and host._library_indexer is None


def test_portal_timing_prefers_external_clock():
    import portal_host_core as core

    clock = SimpleNamespace(value=lambda: 7.0, duration=90.0)
    assert core.portal_timing(SimpleNamespace(external=True, _external_display_clock=clock)) == (7.0, 90.0)
    assert core.portal_timing(SimpleNamespace(external=True)) == (None, 0.0)
    local = SimpleNamespace(external=False, tracker=SimpleNamespace(value=lambda: 3.0, duration=0.0),
                            media=SimpleNamespace(duration=50.0))
    assert core.portal_timing(local) == (3.0, 50.0)


def test_room_core_helpers_need_no_widgets():
    import portal_room_core as core

    assert core.activity_period_ms(True) == 1000 and core.activity_period_ms(False) == 15000
    assert core.join_link(SimpleNamespace(url="http://x/")) == "http://x/"
    assert core.join_link(SimpleNamespace(url="http://x/", join_url=lambda: "http://j/")) == "http://j/"
    assert core.qr_png_or_none("not a room url") is None
    published = []
    host = SimpleNamespace(_closing=False, _portal=None, cfg={}, external=False, media=None,
                           _portal_handle=lambda *_a: {"active": False},
                           _portal_status=SimpleNamespace(publish=published.append),
                           _portal_health_reader=SimpleNamespace(get=lambda *_a: {"ok": 1}))
    core.publish_status(host)
    assert published == [{"active": False, "stream_health": {"ok": 1}}]
    host._closing = True
    core.publish_status(host)
    assert len(published) == 1
