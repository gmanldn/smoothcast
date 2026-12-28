"""Hosted room labels are independent of join identity and playback."""
from portal_room import DEFAULT_ROOM_NAME, PortalRoom, clean_room_name


def test_room_name_is_printable_bounded_and_has_safe_default():
    assert clean_room_name(None) == DEFAULT_ROOM_NAME
    assert clean_room_name("   \n\t") == DEFAULT_ROOM_NAME
    assert clean_room_name("  Living\tRoom \x00 ") == "Living Room"
    assert clean_room_name("x" * 100) == "x" * 40
    assert clean_room_name("<Lounge & cinema>") == "<Lounge & cinema>"


def test_rename_changes_snapshot_revision_without_resetting_membership():
    room = PortalRoom()
    guest = room.join("Sam")
    room.vote(guest.id, "item", True)
    before = room.snapshot(guest.id)
    assert room.set_name("Cinema")
    after = room.snapshot(guest.id)
    assert after["name"] == "Cinema"
    assert after["seq"] == before["seq"] + 1
    assert after["me"]["id"] == guest.id
    assert after["participants"] == before["participants"]
    assert after["activity"] == before["activity"]
    assert room.votes["item"] == {guest.id}
    assert not room.set_name(" Cinema ")
    assert room.seq == after["seq"]


def test_access_reset_does_not_reset_host_room_name():
    room = PortalRoom()
    room.set_name("Kitchen")
    room.join("Guest")
    room.reset_history()
    assert room.snapshot()["name"] == "Kitchen"
    assert room.snapshot()["participants"] == []


def test_host_rename_uses_existing_config_and_status():
    from types import SimpleNamespace

    import portal_room_core

    calls = []
    host = SimpleNamespace(cfg={"room_name": "Your room"},
                           _publish_portal_status=lambda: calls.append("publish"),
                           toast=lambda message: calls.append(message))
    save = lambda cfg: calls.append(("save", dict(cfg)))  # noqa: E731
    portal_room_core.rename_room(host, "  Cinema  ", save=save)
    assert host.cfg["room_name"] == "Cinema"
    assert calls == [("save", {"room_name": "Cinema"}), "publish", "Room name updated"]
    portal_room_core.rename_room(host, "Cinema", save=save)
    assert len(calls) == 3


def test_guest_roster_rename_preserves_selection_and_avoids_unchanged_rebuild():
    """The roster the host publishes keeps the chosen guest across renames, reorders and departures."""
    import portal_host_core as core

    guests = [{"id": "a", "name": "Sam"}, {"id": "b", "name": "Jo"}]
    first = core.guest_roster(guests)
    assert first.roster == (("a", "Sam"), ("b", "Jo")) and first.ids == ("a", "b")
    # Unchanged participants: identical roster, so a consumer can skip the rebuild.
    assert core.guest_roster([dict(g) for g in guests]) == first
    assert core.roster_selection(first.ids, first.ids, "b") == 1

    guests[1]["name"] = "Joseph"
    renamed = core.guest_roster(guests)
    assert renamed != first and renamed.roster[1] == ("b", "Joseph")
    assert renamed.ids == first.ids  # same guests: the selection is unaffected
    assert core.roster_selection(renamed.ids, first.ids, "b") == 1

    guests[1]["online"] = False
    offline = core.guest_roster(guests)
    assert offline.online_names == ("Sam",) and offline.roster == renamed.roster

    reordered = core.guest_roster(guests[::-1])
    assert core.roster_selection(reordered.ids, offline.ids, "b") == 0
    only_sam = core.guest_roster(guests[:1])
    assert core.roster_selection(only_sam.ids, reordered.ids, "b") is None  # no silent reselect
    assert core.roster_selection(only_sam.ids, only_sam.ids, "b") is None
    assert core.roster_selection(core.guest_roster([]).ids, only_sam.ids, "a") is None


def test_named_room_is_visible_before_login_and_escaped():
    import portal

    room = PortalRoom()
    assert room.name == DEFAULT_ROOM_NAME
    assert b'<h2 id="joinTitle">Join the house</h2>' in portal._page()
    room.set_name("<Cinema & __PIN_REQUIRED__>")
    page = portal._page(room_name=room.name, pin_required=False).decode("utf-8")
    assert '<h2 id="joinTitle">Join &lt;Cinema &amp; __PIN_REQUIRED__&gt;</h2>' in page
    assert '<Cinema &' not in page
    assert 'Change my display name' in page
    room.set_name("Kitchen")
    assert b'<h2 id="joinTitle">Join Kitchen</h2>' in portal._page(room_name=room.name, pin_required=True)


def test_live_room_label_updates_join_title_without_rebuilding(monkeypatch):
    import shutil
    import subprocess

    import pytest
    import portal

    if shutil.which("node") is None:
        pytest.skip("requires Node.js")
    page = portal._page().decode("utf-8")
    helper = page[page.index("function renderRoomIdentity("):page.index("function renderRoom(room){")]
    harness = r"""
const assert=require("node:assert/strict");
const window={};
let writes=0;
const node={value:"Join the house",get textContent(){return this.value},set textContent(v){writes++;this.value=v}};
const $=id=>id==="joinTitle"?node:null;
"""
    scenario = r"""
renderRoomIdentity({name:"Cinema"});
assert.equal(node.value,"Join Cinema");
renderRoomIdentity({name:"Cinema"});
assert.equal(writes,1);
renderRoomIdentity({name:"<Lounge>"});
assert.equal(node.value,"Join <Lounge>");
renderRoomIdentity({name:"Your room"});
assert.equal(node.value,"Join the house");
renderRoomIdentity(null);
assert.equal(writes,3);
"""
    result = subprocess.run(["node", "-"], input=harness + helper + scenario,
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr


def test_browser_profile_edits_are_singleflight_and_session_fenced():
    import shutil
    import subprocess

    import pytest
    import portal

    if shutil.which("node") is None:
        pytest.skip("requires Node.js")
    page = portal._page().decode("utf-8")
    helper = page[page.index("let profileEdit=null;"):page.index('$("nameForm").addEventListener("submit",saveProfileName);')]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="first",stalePage=false,joined="",saved="",refreshes=0;
const elements={displayName:{value:"Sam"},saveDisplayName:{disabled:false},profileStatus:{textContent:""}};
const $=id=>elements[id];
const calls=[];
const post=(path,body)=>new Promise((resolve,reject)=>calls.push({path,body,resolve,reject}));
const showJoinedName=name=>{joined=name};
const localStorage={setItem:(key,value)=>{saved=value}};
const refresh=()=>{refreshes++};
const e={preventDefault(){}};
"""
    scenario = r"""
(async()=>{
  const first=saveProfileName(e);
  await saveProfileName(e);
  assert.equal(calls.length,1);
  assert.equal(elements.saveDisplayName.disabled,true);
  elements.displayName.value="New draft";
  calls[0].resolve({participant:{name:"Sam 2"}});
  await first;
  assert.equal(elements.displayName.value,"New draft");
  assert.equal(joined,"Sam 2");
  assert.equal(saved,"Sam 2");
  assert.equal(refreshes,1);
  assert.equal(elements.saveDisplayName.disabled,false);
  const old=saveProfileName(e);
  csrf="second";resetProfileEdit();
  elements.displayName.value="Other";
  const next=saveProfileName(e);
  calls[1].resolve({participant:{name:"Obsolete"}});
  await old;
  assert.equal(joined,"Sam 2");
  assert.equal(elements.saveDisplayName.disabled,true);
  calls[2].reject(Error("Name already used"));
  await next;
  assert.equal(elements.profileStatus.textContent,"Name already used");
  assert.equal(elements.saveDisplayName.disabled,false);
  assert.equal(elements.displayName.value,"Other");
})().catch(err=>{console.error(err);process.exitCode=1});
"""
    result = subprocess.run(["node", "-"], input=harness + helper + scenario,
                            capture_output=True, text=True, timeout=30, check=False)
    assert result.returncode == 0, result.stderr
