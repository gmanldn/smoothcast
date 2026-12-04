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


def test_desktop_rename_uses_existing_config_and_status(monkeypatch):
    import ast
    from pathlib import Path
    from types import SimpleNamespace

    source = Path(__file__).resolve().parents[1] / "src" / "cast_portal_room.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef)
               and n.name == "PortalRoomController")
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                  and n.name == "_rename_portal_room")
    calls = []
    import portal_room_core
    namespace = {"portal_room_core": portal_room_core}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
    owner = SimpleNamespace(cfg={"room_name": "Your room"},
                            _publish_portal_status=lambda: calls.append("publish"),
                            toast=lambda message: calls.append(message))
    rename = namespace["_rename_portal_room"]
    rename(SimpleNamespace(w=owner, save=lambda cfg: calls.append(("save", dict(cfg)))), "  Cinema  ")
    assert owner.cfg["room_name"] == "Cinema"
    assert calls == [("save", {"room_name": "Cinema"}), "publish", "Room name updated"]
    rename(SimpleNamespace(w=owner, save=lambda cfg: calls.append(("save", dict(cfg)))), "Cinema")
    assert len(calls) == 3


def test_guest_roster_rename_preserves_selection_and_avoids_unchanged_rebuild():
    import ast
    from pathlib import Path
    from types import SimpleNamespace

    source = Path(__file__).resolve().parents[1] / "src" / "cast_portal_host.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef)
               and n.name == "PortalHostController")
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef)
                  and n.name == "_sync_portal_guest_roster")
    invalid = 2**32 - 1
    import portal_host_core
    ns = {"portal_host_core": portal_host_core,
          "Gtk": SimpleNamespace(StringList=SimpleNamespace(new=list),
                                 INVALID_LIST_POSITION=invalid)}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), ns)
    class Dropdown:
        selected = 0
        def __init__(self):
            self.models = []
        def get_selected(self):
            return self.selected
        def set_selected(self, value):
            self.selected = value
        def set_model(self, value):
            self.models.append(value)
            self.selected = 0
        def set_sensitive(self, value):
            self.sensitive = value

    drop = Dropdown()
    glance_updates = []
    owner = SimpleNamespace(portal_guest_dropdown=drop, portal_guest_ids=(),
                            portal_revoke_button=SimpleNamespace(set_sensitive=lambda _: None),
                            _sync_room_glance=lambda: glance_updates.append(True))
    sync = ns["_sync_portal_guest_roster"]
    guests = [{"id": "a", "name": "Sam"}, {"id": "b", "name": "Jo"}]
    owner_ctl = SimpleNamespace(w=owner)
    sync(owner_ctl, guests)
    drop.selected = 1
    owner_ctl = SimpleNamespace(w=owner)
    sync(owner_ctl, guests)
    assert len(drop.models) == 1
    guests[1]["name"] = "Joseph"
    owner_ctl = SimpleNamespace(w=owner)
    sync(owner_ctl, guests)
    assert drop.models[-1] == ["Sam", "Joseph"]
    assert owner.portal_guest_ids[drop.selected] == "b"
    model_count = len(drop.models)
    guests[1]["online"] = False
    owner_ctl = SimpleNamespace(w=owner)
    sync(owner_ctl, guests)
    assert owner.portal_guest_online_names == ("Sam",)
    assert len(drop.models) == model_count
    assert glance_updates[-1]
    sync(owner_ctl, guests[::-1])
    assert drop.selected == 0 and owner.portal_guest_ids[0] == "b"
    sync(owner_ctl, guests[:1])
    assert drop.selected == invalid
    sync(owner_ctl, guests[:1])
    assert drop.selected == invalid
    sync(owner_ctl, [])
    assert not drop.sensitive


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
