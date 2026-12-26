"""Ring1 acquisition action categories: real authority, real renderer, fake boundaries.

One Node process exercises the production snapshot-to-DOM path. No browser, network,
sleep, receiver or external acquisition. The expected table is independent of the
implementation; the same category contract applies to YouTube and BitTorrent.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

import link_acquisition as links
from portal_page_js import JS
from test_queue_cancel_transferring import DOM, _script

OWNER = "owner"
HOST = "host"
GUEST = "guest"
REVOKED = "revoked"
SOURCES = [
    "https://www.youtube.com/watch?v=abcdefghijk",
    "magnet:?xt=urn:btih:" + "a" * 40,
]

# stage, recorded owner, current actor, host authority, interrupted,
# expected server flags (Cancel, Retry, Remove), expected visible controls.
CASES = [
    ("pending", OWNER, OWNER, False, False, (True, False, False), ["Cancel"]),
    ("resolving", OWNER, OWNER, False, False, (True, False, False), ["Cancel"]),
    ("downloading", OWNER, OWNER, False, False, (True, False, False), ["Cancel"]),
    ("verifying", OWNER, OWNER, False, False, (True, False, False), ["Cancel"]),
    ("queueing", OWNER, OWNER, False, False, (False, False, False), []),
    ("failed", OWNER, OWNER, False, False, (False, True, True), ["Retry", "Remove"]),
    ("failed", OWNER, GUEST, False, False, (False, True, True), ["Retry", "Remove"]),
    ("failed", OWNER, HOST, True, False, (False, True, True), ["Retry", "Remove"]),
    ("failed", REVOKED, HOST, True, False, (False, True, True), ["Retry", "Remove"]),
    ("failed", REVOKED, GUEST, False, False, (False, True, True), ["Retry", "Remove"]),
    ("failed", REVOKED, REVOKED, True, False, (False, False, False), []),
    ("downloading", REVOKED, HOST, True, False, (False, False, False), []),
    ("delivery_uncertain", REVOKED, HOST, True, False, (False, False, False), []),
    ("failed", "", HOST, True, False, (False, True, True), ["Retry", "Remove"]),
    ("failed", "", GUEST, False, False, (False, True, True), ["Retry", "Remove"]),
    ("failed", "", REVOKED, True, False, (False, False, False), []),
    ("downloading", REVOKED, REVOKED, False, False, (False, False, False), []),
    ("ready", OWNER, OWNER, False, False, (False, False, False), None),
    ("delivery_uncertain", OWNER, OWNER, False, False, (False, False, False), []),
    ("cancelled", OWNER, OWNER, False, False, (False, True, False), None),
    ("cancelled", "", GUEST, False, True, (False, True, False), ["Retry"]),
    ("cancelled", "", REVOKED, False, True, (False, False, False), None),
]


class Provider:
    def capabilities(self):
        return {"youtube": True, "magnet": True}

    def acquire(self, *_args, **_kwargs):
        pytest.fail("Ring1 attempted external acquisition")


@pytest.fixture
def room(tmp_path, monkeypatch):
    delivered, scheduled = [], []
    jobs = links.LinkJobs(tmp_path, Provider(), lambda *args: delivered.append(args),
                          lambda owner: owner in {OWNER, HOST, GUEST})
    monkeypatch.setattr(jobs, "_start_worker", scheduled.append)
    try:
        yield jobs, scheduled, delivered
    finally:
        jobs.close()


def _seed(jobs, url, stage, owner, interrupted=False):
    job = links._Job("a" * 24, owner, "fixture", links.parse_link(url),
                     stage=stage, title="Fixture", interrupted=interrupted)
    jobs._jobs.clear()
    jobs._requests.clear()
    jobs._jobs[job.id] = job
    return job


def _client_program():
    # renderLinkJobs calls the readiness helpers defined just above it; run the real ones.
    start = JS.index("function hostLinkReadiness(")
    render = JS[start:JS.index("if(linkForm&&", start)]
    return DOM + _script() + """
let linkCapabilities={},linkOwnerEnabled=null,linkLocalPrerequisites=null,linkStorageAvailable=null,linkSignature="";
const updateLinkControls=()=>{};
""" + render


def _run_client(checks, cases):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; queue UI contract is unverified")
    program = _client_program() + "\nconst CASES=" + json.dumps(cases) + ";\n" + checks
    result = subprocess.run([node, "-"], input=program, text=True, capture_output=True,
                            check=True, timeout=60)  # node start-up alone can exceed 10 s on a loaded Windows runner
    return json.loads(result.stdout)


MATRIX = r"""
const output=[];
for(const fixture of CASES){
  renderLinkJobs({link_jobs:[]});paintIncoming();
  const snapshot=JSON.stringify(fixture);
  renderLinkJobs({link_jobs:[fixture]});paintIncoming();
  const row=queue.children[0];
  const visible=row?row.children[1].children.filter(b=>b.tagName==="button"&&!b.hidden):[];
  renderLinkJobs({link_jobs:[fixture]});paintIncoming();
  output.push({actions:row?visible.map(b=>b.textContent):null,
    identity:queue.children[0]===row,unchanged:JSON.stringify(fixture)===snapshot,
    enabled:visible.every(b=>!b.disabled&&!!b.getAttribute("aria-label"))});
}
console.log(JSON.stringify(output));
"""


def _category_matrix(jobs):
    for url in SOURCES:
        for stage, owner, actor, host, interrupted, flags, controls in CASES:
            _seed(jobs, url, stage, owner, interrupted)
            yield jobs.snapshot(actor, host=host)[0], flags, controls


def test_queue_server_authority_category_matrix(room):
    jobs, scheduled, delivered = room
    for row, flags, _controls in _category_matrix(jobs):
        assert tuple(row[key] for key in ("can_cancel", "can_retry", "can_remove")) == flags
    assert not scheduled and not delivered


def test_queue_action_category_matrix(room):
    jobs, scheduled, delivered = room
    snapshots, expected = [], []
    for row, _flags, controls in _category_matrix(jobs):
        snapshots.append(row)
        expected.append({"actions": controls, "identity": True, "unchanged": True, "enabled": True})
    assert _run_client(MATRIX, snapshots) == expected
    assert not scheduled and not delivered


@pytest.mark.parametrize("url", SOURCES)
@pytest.mark.parametrize("order", ["remove-first", "retry-first"])
def test_failed_actions_have_real_mutation_and_no_duplicate_admission(room, url, order):
    jobs, scheduled, delivered = room
    job = _seed(jobs, url, "failed", "")
    with pytest.raises(links.LinkError) as denied:
        jobs.remove_failed(REVOKED, job.id)
    assert denied.value.status == 401
    with pytest.raises(links.LinkError) as denied:
        jobs.retry(REVOKED, job.id)
    assert denied.value.status == 401
    if order == "remove-first":
        jobs.remove_failed(GUEST, job.id)
        with pytest.raises(links.LinkError) as missing:
            jobs.retry(GUEST, job.id)
        assert missing.value.status == 404
        assert jobs.snapshot() == [] and not scheduled
    else:
        new = jobs.retry(GUEST, job.id)
        assert jobs.retry(GUEST, job.id) == new
        jobs.remove_failed(GUEST, job.id)
        assert [(row["id"], row["stage"]) for row in jobs.snapshot()] == [(new, "pending")]
        assert [entry.id for entry in scheduled] == [new]
    assert not delivered


def test_revoked_owner_cannot_cancel_even_before_transport_check(room):
    jobs, scheduled, delivered = room
    job = _seed(jobs, SOURCES[0], "downloading", REVOKED)
    with pytest.raises(links.LinkError) as denied:
        jobs.cancel(REVOKED, job.id)
    assert denied.value.status == 401
    assert not job.cancel.is_set() and job.stage == "downloading"
    assert not scheduled and not delivered


TRANSITIONS = r"""
(async()=>{
  const output=[];
  for(const fixture of CASES){
    for(const verb of ["retry","remove"]){
      renderLinkJobs({link_jobs:[]});paintIncoming();
      renderLinkJobs({link_jobs:[fixture]});paintIncoming();
      const row=queue.children[0],buttons=row.children[1].children;
      const button=buttons[verb==="retry"?1:2],other=buttons[verb==="retry"?2:1];
      let reject;
      postImpl=()=>new Promise((_,no)=>{reject=no});
      const before=posts.length,done=button.click();
      renderLinkJobs({link_jobs:[{...fixture,error:"New diagnostic"}]});paintIncoming();
      const preserved=row===queue.children[0]&&button===row.children[1].children[verb==="retry"?1:2];
      const blocked=button.disabled&&other.disabled;
      other.click();button.click();
      const requests=posts.slice(before);
      reject(Error("Synthetic request failure"));await done;
      const recovered=!button.disabled&&!other.disabled&&els.queueFeedback.textContent==="Synthetic request failure";
      postImpl=async()=>({message:"Accepted"});
      await button.click();
      const success=posts.slice(before+1);
      renderLinkJobs({link_jobs:[]});paintIncoming();
      output.push({preserved,blocked,requests,recovered,success,gone:queue.children.length===0});
    }
  }
  console.log(JSON.stringify(output));
})().catch(error=>{console.error(error);process.exitCode=1});
"""


def test_queue_action_click_category_routes_polling_and_error_recovery(room):
    jobs, scheduled, delivered = room
    snapshots, expected = [], []
    for url in SOURCES:
        _seed(jobs, url, "failed", "")
        row = jobs.snapshot(GUEST)[0]
        snapshots.append(row)
        for verb in ("retry", "remove"):
            request = [["/api/link-jobs/" + verb, {"id": row["id"]}]]
            expected.append({"preserved": True, "blocked": True, "requests": request,
                             "recovered": True, "success": request, "gone": True})
    assert _run_client(TRANSITIONS, snapshots) == expected
    assert not scheduled and not delivered


@pytest.mark.parametrize("url", SOURCES)
@pytest.mark.parametrize("verb", ["retry", "remove_failed"])
def test_host_recovers_failed_job_after_session_expiry(room, url, verb):
    jobs, scheduled, delivered = room
    job = _seed(jobs, url, "failed", OWNER)
    action = getattr(jobs, verb)
    for actor, host in [(HOST, True), (GUEST, False)]:
        row = jobs.snapshot(actor, host=host)[0]
        assert row["can_retry"] and row["can_remove"]
    jobs.owner_active = lambda actor: actor in {HOST, GUEST}
    for actor, host in [(HOST, True), (GUEST, False)]:
        row = jobs.snapshot(actor, host=host)[0]
        assert row["can_retry"] and row["can_remove"]
    with pytest.raises(links.LinkError) as denied:
        action(OWNER, job.id, host=True)
    assert denied.value.status == 401
    if verb == "retry":
        new = action(GUEST, job.id)
        assert [entry.id for entry in scheduled] == [new]
        assert jobs._jobs[new].owner == GUEST
        assert action(HOST, job.id, host=True) == new
        assert len(scheduled) == 1
    else:
        action(GUEST, job.id)
        assert jobs.snapshot() == [] and not scheduled
    assert not delivered


@pytest.mark.parametrize("url", SOURCES)
@pytest.mark.parametrize("stage", ["downloading", "queueing", "delivery_uncertain", "ready", "cancelled"])
def test_host_recovery_does_not_extend_beyond_failed_receipts(room, url, stage):
    jobs, scheduled, delivered = room
    job = _seed(jobs, url, stage, REVOKED)
    row = jobs.snapshot(HOST, host=True)[0]
    assert not any(row[k] for k in ("can_cancel", "can_retry", "can_remove"))
    for action in (jobs.retry, jobs.remove_failed, jobs.cancel):
        kwargs = {} if action == jobs.cancel else {"host": True}
        with pytest.raises(links.LinkError) as denied:
            action(HOST, job.id, **kwargs)
        assert denied.value.status == 404
    assert jobs._jobs[job.id].stage == stage and not scheduled and not delivered


LIFETIME = r"""
(async()=>{
  const output=[];
  for(const pair of CASES){
    const [a,b]=pair;
    const row=id=>queue.children.find(r=>r.dataset.incomingId==="j"+id);
    const controls=id=>row(id).children[1].children.slice(1);
    const visible=id=>controls(id).filter(n=>!n.hidden).map(n=>n.textContent);
    const poll=jobs=>{renderLinkJobs({link_jobs:jobs});paintIncoming()};
    poll([]);
    poll([{...a,stage:"downloading",can_cancel:true,can_retry:false,can_remove:false},b]);
    const first=row(a.id),second=row(b.id),[retry,remove]=controls(a.id);
    const initial=[visible(a.id),visible(b.id)];
    const initialOrder=queue.children.map(n=>n.dataset.incomingId);
    poll([b,a]);
    const failed=[visible(a.id),visible(b.id)];
    const failedOrder=queue.children.map(n=>n.dataset.incomingId);
    const preserved=first===row(a.id)&&second===row(b.id)
      &&controls(a.id)[0]===retry&&controls(a.id)[1]===remove;
    poll([b,{...a,can_retry:false,can_remove:false}]);
    const denied=visible(a.id);
    const before=posts.length;
    retry.click();remove.click();
    const hiddenCannotPost=posts.length===before;
    poll([a,b]);poll([a,b]);
    const recovered=visible(a.id);
    const stable=first===row(a.id)&&second===row(b.id)&&controls(a.id)[1]===remove;
    const enabled=controls(a.id).every(n=>!n.disabled);
    postImpl=async()=>({message:"Accepted"});
    await controls(b.id)[0].click();
    await controls(a.id)[1].click();
    const routes=posts.slice(before);
    poll([{...b,superseded:true},a]);
    const supersededGone=!row(b.id);
    poll([]);
    const cleared=queue.children.length===0;
    poll([a,b]);
    const rebuilt=[visible(a.id),visible(b.id)];
    const fresh=first!==row(a.id)&&second!==row(b.id)
      &&[...controls(a.id),...controls(b.id)].every(n=>!n.disabled);
    output.push({initial,initialOrder,failed,failedOrder,preserved,denied,hiddenCannotPost,recovered,stable,
      enabled,routes,supersededGone,cleared,rebuilt,fresh,rebuiltOrder:queue.children.map(n=>n.dataset.incomingId)});
  }
  console.log(JSON.stringify(output));
})().catch(error=>{console.error(error);process.exitCode=1});
"""


def test_queue_actions_survive_state_authority_reorder_and_reconstruction():
    cases, expected = [], []
    both = ["Retry", "Remove"]
    for first, second in [("youtube", "magnet"), ("magnet", "youtube"),
                          ("magnet", "magnet"), ("youtube", "youtube")]:
        a = {"id": "a" * 24, "kind": first, "title": "Same title", "stage": "failed",
             "can_retry": True, "can_remove": True, "can_cancel": False}
        b = {**a, "id": "b" * 24, "kind": second}
        cases.append([a, b])
        # Explicit owner policy (#7788): pending YouTube is at the tail.
        # Within each source class, status order still determines row order.
        a_id, b_id = "j" + a["id"], "j" + b["id"]
        initial_order = [b_id, a_id] if first == "youtube" and second == "magnet" else [a_id, b_id]
        failed_order = [a_id, b_id] if first == "magnet" and second == "youtube" else [b_id, a_id]
        expected.append({
            "initial": [["Cancel"], both], "initialOrder": initial_order,
            "failed": [both, both], "failedOrder": failed_order, "preserved": True,
            "denied": [], "hiddenCannotPost": True, "recovered": both, "stable": True,
            "enabled": True, "routes": [["/api/link-jobs/retry", {"id": b["id"]}],
                                       ["/api/link-jobs/remove", {"id": a["id"]}]],
            "supersededGone": True, "cleared": True, "rebuilt": [both, both], "fresh": True,
            "rebuiltOrder": initial_order,
        })
    assert _run_client(LIFETIME, cases) == expected


def test_journey_host_enqueue_uses_live_revision_and_ordered_queue_store():
    from browser_journeys import RoomHost

    host = RoomHost(["playing.mkv", "following.mkv"])
    host.now_playing = "playing.mkv"
    revision = host._portal_observe_queue()
    host._enqueue(["verified.mkv"], position=1, expected_revision=revision)
    assert host.queue == ["playing.mkv", "verified.mkv", "following.mkv"]
    assert host._portal_observe_queue() == revision + 1
    host._enqueue(["stale.mkv"], position=1, expected_revision=revision)
    assert host.queue == ["playing.mkv", "verified.mkv", "following.mkv"]
    host._enqueue(["verified.mkv"], position=0, expected_revision=revision + 1)
    assert host._portal_observe_queue() == revision + 1
    host._enqueue(["append.mkv"])
    assert host.queue == ["playing.mkv", "verified.mkv", "following.mkv", "append.mkv"]
    assert host._portal_observe_queue() == revision + 2
    assert host.now_playing == "playing.mkv"


# Exercise the real transport as well as the renderer: mocking post() itself
# would never detect the missing deadline on an acquisition action subroute.
ACQUISITION_TIMEOUTS = r"""
let timeoutMode="headers",timers=new Map(),nextTimer=0,refreshes=0;
const stalePage=false,csrf="fixture-session",clientHeaders={};
const setTimeout=(fn,ms)=>{timers.set(++nextTimer,{fn,ms});return nextTimer};
const clearTimeout=id=>timers.delete(id);
const fetch=async(path,options)=>{
  posts.push([path,JSON.parse(options.body)]);
  assert.equal(options.headers["X-CSRF-Token"],csrf);
  assert.ok(options.signal,"every acquisition action needs a deadline");
  const hanging=()=>new Promise((_,reject)=>{
    options.signal.addEventListener("abort",()=>reject(Error("aborted")),{once:true});
  });
  if(timeoutMode==="headers")return hanging();
  if(timeoutMode==="body")return {ok:true,json:hanging};
  return {ok:true,json:async()=>({message:"Accepted"})};
};
async function expire(){
  await Promise.resolve();await Promise.resolve();
  assert.equal(timers.size,1);
  const timer=[...timers.values()][0];
  assert.equal(timer.ms,10000);
  timer.fn();
}
(async()=>{
  const output=[];
  for(const kind of ["youtube","magnet"]){
    for(const mode of ["headers","body"]){
      timeoutMode=mode;
      const body={url:"synthetic-"+kind,request_id:"same-request"};
      const before=posts.length;
      const pending=post("/api/link-jobs",body);
      const rejected=assert.rejects(pending,/check Queue.*may have succeeded/i);
      await expire();await rejected;
      assert.equal(timers.size,0);
      assert.deepEqual(posts.slice(before),[["/api/link-jobs",body]]);
      timeoutMode="ok";await post("/api/link-jobs",body);
      assert.deepEqual(posts.slice(before),[["/api/link-jobs",body],["/api/link-jobs",body]]);
      assert.equal(timers.size,0);
      output.push([kind,mode,"start"]);
      for(const verb of ["cancel","retry","remove"]){
        timeoutMode=mode;
        const id="a".repeat(24),failed=verb!=="cancel";
        const job={id,kind,title:"Fixture",stage:failed?"failed":"downloading",
          can_cancel:!failed,can_retry:failed,can_remove:failed};
        const poll=jobs=>{renderLinkJobs({link_jobs:jobs});paintIncoming()};
        poll([]);poll([job]);
        const row=queue.children[0],buttons=row.children[1].children;
        const button=buttons[verb==="remove"?2:1],count=posts.length,refreshCount=refreshes;
        assert.equal(button.hidden,false);
        const action=button.click();
        assert.equal(button.disabled,true);
        button.click();
        if(failed){assert.ok(buttons[1].disabled&&buttons[2].disabled);buttons[verb==="remove"?1:2].click()}
        await expire();await action;
        assert.equal(timers.size,0);
        assert.equal(refreshes,refreshCount+1);
        assert.equal(row,queue.children[0]);
        assert.equal(button.disabled,false);
        if(failed)assert.ok(!buttons[1].disabled&&!buttons[2].disabled);
        assert.match(els.queueFeedback.textContent,/check Queue.*may have succeeded/i);
        assert.deepEqual(posts.slice(count),[["/api/link-jobs/"+verb,{id}]]);
        // A late authoritative status can confirm the mutation without replay.
        poll([]);assert.equal(queue.children.length,0);
        assert.equal(posts.length,count+1);
        output.push([kind,mode,verb]);
      }
    }
  }
  console.log(JSON.stringify(output));
})().catch(error=>{console.error(error);process.exitCode=1});
"""


def test_acquisition_action_family_times_out_and_releases_real_queue_controls():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; transport UI contract is unverified")
    start = JS.index("async function post(path,body){")
    transport = JS[start:JS.index("\nconst keepScreenOn=", start)]
    fake_post = "async function post(path,body){posts.push([path,body]);return postImpl(path,body)}"
    program = _client_program()
    assert program.count(fake_post) == 1
    assert program.count("async function refresh(){}") == 1
    program = program.replace(fake_post, transport).replace(
        "async function refresh(){}", "async function refresh(){refreshes++}")
    result = subprocess.run([node, "-"], input=program + ACQUISITION_TIMEOUTS,
                            text=True, capture_output=True, check=True, timeout=10)
    assert json.loads(result.stdout) == [
        [kind, mode, verb] for kind in ("youtube", "magnet")
        for mode in ("headers", "body") for verb in ("start", "cancel", "retry", "remove")]


# Independent product-level oracle: never derive expected guest permissions
# from the current route table (that would bless accidental host-only changes).
@pytest.mark.parametrize("method,path", [
    ("GET", "/api/status"), ("GET", "/api/events"), ("GET", "/api/search"),
    ("GET", "/api/libraries"), ("GET", "/api/media/item1"),
    ("GET", "/api/mesh"), ("GET", "/api/network"),
    ("GET", "/api/screens"), ("POST", "/api/screens/abcdef01/command"),
    ("POST", "/api/action"), ("POST", "/api/pool"),
    ("POST", "/api/mix-projects"), ("POST", "/api/profile"),
    ("POST", "/api/share"), ("POST", "/api/share/pull"),
    ("POST", "/api/uploads"), ("POST", "/api/uploads/target"),
    ("PUT", "/api/uploads/fixture"), ("DELETE", "/api/uploads/fixture"),
    ("POST", "/api/uploads/fixture/complete"),
    ("POST", "/api/link-jobs"), ("POST", "/api/link-jobs/cancel"),
    ("POST", "/api/link-jobs/retry"), ("POST", "/api/link-jobs/remove"),
    ("POST", "/api/search/youtube"), ("POST", "/api/search/magnets"),
    ("POST", "/api/receivers"),
])
def test_default_guest_shared_routes_do_not_require_host(method, path):
    import api_spec
    import room_policy

    required = api_spec.required_capability(path, method)
    assert required is not None, (method, path, "must remain authenticated")
    assert required in room_policy.capabilities_for("house_guest"), (method, path)
    assert required != "room:host"


def test_participant_moderation_remains_host_only():
    import api_spec
    import room_policy

    required = api_spec.required_capability("/api/room/access", "POST")
    assert required == "room:host"
    for preset in room_policy.PRESETS:
        assert required not in room_policy.capabilities_for(preset)


INFLIGHT_SNAPSHOT_LOSS = r"""
(async()=>{
  const output=[];
  for(const fixture of CASES){
    const {kind,verb,loss}=fixture,id="a".repeat(24);
    const job={id,kind,title:"Fixture",stage:verb==="cancel"?"downloading":"failed",
      can_cancel:verb==="cancel",can_retry:verb!=="cancel",can_remove:verb!=="cancel"};
    const poll=jobs=>{renderLinkJobs({link_jobs:jobs});paintIncoming()};
    const actions=()=>queue.children[0].children[1].children.slice(1);
    const visible=()=>actions().filter(b=>!b.hidden);
    poll([]);poll([job]);
    let reject;
    postImpl=()=>new Promise((_,no)=>{reject=no});
    const before=posts.length,done=actions()[verb==="remove"?1:0].click();
    const inFlightBefore=visible().every(b=>b.disabled);
    if(loss==="missing")poll([]);
    else poll([{...job,can_retry:false,can_remove:false,can_cancel:false}]);
    poll([job]);
    const restored=visible(),fenced=restored.length>0&&restored.every(b=>b.disabled);
    for(const button of restored)button.click();
    // Even a direct action call may not bypass the renderer's disabled state.
    const competing=actOnQueueLink({id,verb:verb==="remove"?"retry":"remove"});
    const requests=posts.slice(before);
    if(requests.length!==1||!fenced)throw Error("Duplicate or unfenced acquisition action");
    reject(Error("Synthetic lost response"));await done;await competing;
    const enabled=visible().length>0&&visible().every(b=>!b.disabled);
    postImpl=async()=>({message:"Accepted"});
    await actions()[verb==="remove"?1:0].click();
    poll([]);
    output.push({inFlightBefore,fenced,requests,enabled,
      retried:posts.slice(before+1),gone:queue.children.length===0});
  }
  console.log(JSON.stringify(output));
})().catch(error=>{console.error(error);process.exitCode=1});
"""


def test_inflight_queue_action_fence_survives_snapshot_loss_and_permission_changes():
    fixtures, expected = [], []
    for kind in ("youtube", "magnet"):
        for verb in ("cancel", "retry", "remove"):
            for loss in ("missing", "permission"):
                fixtures.append({"kind": kind, "verb": verb, "loss": loss})
                request = [["/api/link-jobs/" + verb, {"id": "a" * 24}]]
                expected.append({"inFlightBefore": True, "fenced": True, "requests": request,
                                 "enabled": True, "retried": request, "gone": True})
    assert _run_client(INFLIGHT_SNAPSHOT_LOSS, fixtures) == expected


@pytest.mark.parametrize("url", SOURCES)
@pytest.mark.parametrize("target", ["latest", "stale"])
@pytest.mark.parametrize("save_ok", [True, False])
def test_remove_failed_chain_never_resurrects_superseded_receipts(room, url, target, save_ok, monkeypatch):
    jobs, scheduled, delivered = room
    source = links.parse_link(url)
    other = links.parse_link(next(candidate for candidate in SOURCES if candidate != url))
    # Explicit insertion order is the attempt history, not the lexical ID.
    history = [
        ("f", source, "failed"),
        ("b", other, "failed"),
        ("e", source, "ready"),
        ("d", source, "failed"),
        ("c", source, "delivery_uncertain"),
        ("a", source, "failed"),
    ]
    for char, identity, stage in history:
        job = links._Job(char * 24, OWNER, "request-" + char, identity,
                         stage=stage, title="Identical title")
        jobs._jobs[job.id] = job
        jobs._remember_request(OWNER, job.request, job.id)
        jobs._remember_request(GUEST, job.request, job.id)
    selected = ("a" if target == "latest" else "d") * 24
    before = list(jobs._jobs)
    requests = dict(jobs._requests)
    before_revision = jobs.revision()
    before_visible = [row["id"] for row in jobs.snapshot(GUEST)
                      if row["stage"] == "failed" and not row["superseded"]]
    assert before_visible == ["b" * 24, "a" * 24]
    assert jobs._save()
    calls = []
    save = jobs._save

    def save_once():
        calls.append(tuple(jobs._jobs))
        return save() if save_ok else False

    monkeypatch.setattr(jobs, "_save", save_once)
    if save_ok:
        jobs.remove_failed(GUEST, selected)
        expected = [char * 24 for char in ("bec" if target == "latest" else "beca")]
        assert list(jobs._jobs) == expected
        assert jobs.revision() == before_revision + 1
        assert calls == [tuple(expected)]
        assert dict(jobs._requests) == {key: value for key, value in requests.items() if value in expected}
        visible = [row["id"] for row in jobs.snapshot(GUEST)
                   if row["stage"] == "failed" and not row["superseded"]]
        assert visible == (["b" * 24] if target == "latest" else ["b" * 24, "a" * 24])
    else:
        with pytest.raises(links.LinkError) as denied:
            jobs.remove_failed(GUEST, selected)
        assert denied.value.status == 503
        assert list(jobs._jobs) == before
        assert dict(jobs._requests) == requests and jobs.revision() == before_revision
        assert len(calls) == 1
    journal = json.loads((jobs.root / "acquisition-journal.json").read_text("utf-8"))
    assert [entry["id"] for entry in journal["jobs"]] == list(jobs._jobs)
    assert not scheduled and not delivered


@pytest.mark.parametrize("url", SOURCES)
@pytest.mark.parametrize("stage,expected", [("failed", (False, True, True)),
                                            ("downloading", (True, False, False)),
                                            ("delivery_uncertain", (False, False, False))])
@pytest.mark.parametrize("actor,host,preset", [
    (OWNER, False, "house_guest"), (OWNER, False, "view_only"),
    (GUEST, False, "house_guest"), (GUEST, False, "view_only"),
    (HOST, True, "view_only"), (REVOKED, False, "house_guest"),
])
def test_acquisition_projection_matches_effective_room_capability(room, url, stage, expected,
                                                          actor, host, preset):
    import portal_queue_http
    import room_policy

    jobs, scheduled, delivered = room
    job = _seed(jobs, url, stage, actor if stage == "downloading" else OWNER)
    capabilities = (set(room_policy.CAPABILITIES) if host else room_policy.capabilities_for(preset))
    rows = portal_queue_http.acquisition_rows(jobs, actor, capabilities, host=host)
    assert len(rows) == 1 and rows[0]["id"] == job.id
    permitted = actor != REVOKED and (host or preset == "house_guest")
    assert tuple(rows[0][key] for key in ("can_cancel", "can_retry", "can_remove")) == (
        expected if permitted else (False, False, False))
    assert rows[0]["stage"] == stage and not scheduled and not delivered


def test_acquisition_projection_handles_missing_service_and_policy_changes(room):
    import portal_queue_http

    jobs, scheduled, delivered = room
    job = _seed(jobs, SOURCES[0], "failed", OWNER)
    assert portal_queue_http.acquisition_rows(None, OWNER, {"link:acquire"}) == []
    for permitted in (True, False, True):
        rows = portal_queue_http.acquisition_rows(
            jobs, GUEST, {"link:acquire"} if permitted else {"room:read"})
        assert len(rows) == 1 and rows[0]["id"] == job.id
        assert rows[0]["can_retry"] is permitted and rows[0]["can_remove"] is permitted
    assert not scheduled and not delivered



def test_clear_queue_file_draft_is_local_and_never_clears_a_transfer():
    """Ring1: real review state and discard handler, deterministic file/DOM fakes."""
    from portal_page_upload_js import JS as UPLOAD_JS
    from test_portal_pane_contract import _tree

    tree = _tree()
    assert tree.tags["clearUploadSelection"] == "button"
    assert tree.attrs["clearUploadSelection"]["type"] == "button"
    assert "hidden" in tree.attrs["clearUploadSelection"]
    assert "uploadCard" in tree.ancestors["clearUploadSelection"]
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; draft review behaviour is unverified")
    start = UPLOAD_JS.index("function updateUploadControls(){")
    controls = UPLOAD_JS[start:UPLOAD_JS.index("let batchCastTarget=", start)]
    start = UPLOAD_JS.index("function clearUploadSelection(){")
    clear = UPLOAD_JS[start:UPLOAD_JS.index("function announceBatch(", start)]
    harness = r"""
const assert=require("node:assert/strict");
let uploading=false,pendingUpload=null,batchFiles=null,batchIndex=0,cancelUpload=false;
let quickCastIntent=true,ended=0,views=[],localClears=0,feedbacks=0,focused="";
const accepted=[{id:"accepted"}],linkDraft={value:"https://youtu.be/abcdefghijk"};
const picker={files:[],set value(value){assert.equal(value,"");this.files=[]}};
const elements={videoFile:picker,uploadQueue:{checked:false},uploadButton:{},
  clearUploadSelection:{hidden:true,disabled:true,addEventListener(name,fn){this.click=fn}},
  uploadSelectionSummary:{},transferDestination:{},uploadCard:{dataset:{}},
  pauseUpload:{},cancelUpload:{},queueFeedback:{},linkInput:linkDraft,
  openUploadEntry:{disabled:false,focus(){focused="opener"}},
  reloadNow:{focus(){focused="reload"}}};
const $=id=>elements[id],endQuickCastFlow=()=>ended++,
  setLocalUploads=files=>{assert.deepEqual(files,[]);localClears++},
  transferView=(...args)=>views.push(args),showError=(id,msg)=>{assert.equal(id,"uploadStatus");assert.equal(msg,"");feedbacks++};
const clearButton=elements.clearUploadSelection;
const file={name:"review.mp4",size:100};
"""
    checks = r"""
updateUploadControls();assert(clearButton.hidden&&clearButton.disabled);
clearButton.click();assert.equal(localClears,0);
for(const selection of [[file],[file,{name:"song.mp3",size:4}],[{name:"bad.txt",size:1}]]){
  picker.files=selection;elements.uploadQueue.checked=false;quickCastIntent=true;
  updateUploadControls();assert(!clearButton.hidden&&!clearButton.disabled);
  assert.equal(elements.uploadCard.dataset.review,"active");
  clearButton.click();assert.deepEqual(picker.files,[]);
  assert(elements.uploadQueue.checked&&!quickCastIntent);
  assert(clearButton.hidden&&clearButton.disabled&&elements.uploadButton.disabled);
  assert.equal(elements.uploadCard.dataset.review,"idle");
  assert.equal(focused,"opener");assert.match(elements.queueFeedback.textContent,/Nothing was sent/);
}
for(const mode of ["uploading","pending","batch"]){
  uploading=mode==="uploading";pendingUpload=mode==="pending"?{name:file.name,received:1,size:100}:null;
  batchFiles=mode==="batch"?[file]:null;picker.files=[file];quickCastIntent=true;
  updateUploadControls();assert(clearButton.hidden&&clearButton.disabled);
  clearButton.click();assert.equal(picker.files[0],file);assert(quickCastIntent);
  assert.equal(localClears,3);assert.equal(ended,3);
}
uploading=false;pendingUpload=null;batchFiles=null;elements.openUploadEntry.disabled=true;
updateUploadControls();clearButton.click();assert.equal(focused,"reload");
assert.equal(localClears,4);assert.equal(ended,4);assert.equal(feedbacks,4);
assert.deepEqual(views,[["choose"],["choose"],["choose"],["choose"]]);
assert.deepEqual(accepted,[{id:"accepted"}]);assert.equal(linkDraft.value,"https://youtu.be/abcdefghijk");
"""
    result = subprocess.run([node, "-"], input=harness + controls + clear + checks,
                            text=True, capture_output=True, check=False, timeout=30)
    assert result.returncode == 0, result.stderr


def test_accepted_queue_classic_actions_survive_state_updates():
    """Ring1: execute the production accepted-row renderer against a fake DOM."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; accepted queue contract is unverified")
    start = JS.index("function renderQueue(")
    render = JS[start:JS.index("let statusRequest=", start)]
    harness = r"""
let queuePressed=false,deferredQueue=null,queueRevision=0,queueState=[];
let queuePlayingId=null,queueLimit=100,queueRenderKey=null,queueBulkRemoving=false;
let pendingQueueAnnouncement=null;
const selectedQueueIds=new Set();
const updateQueueBulkControls=()=>{},announceQueueMove=()=>{},paintIncoming=()=>{};
const appendQueueFacts=()=>{};
const rows=[{id:"a",title:"First"},{id:"b",title:"Second"},{id:"c",title:"Third"}];
"""
    checks = r"""
renderQueue(rows,1);
const original=queue.children.slice();
const actions=["vote","play","move-earlier","move-later","next","remove"];
for(const row of original){
  const buttons=row.children[1].children;
  assert.deepEqual(buttons.map(b=>b.dataset.queueAction),actions);
  assert.deepEqual(buttons.map(b=>b.getAttribute("data-entry-action")==="true"),[false,true,false,false,false,false]);
  assert.deepEqual(buttons.map(b=>b.className.includes("secondary")),[false,false,true,true,true,true]);
  assert(buttons.every(b=>b.title&&b.getAttribute("aria-label")&&!b.hidden));
  assert.equal(buttons[0].getAttribute("aria-pressed"),"false");
}
assert.deepEqual(original[0].children[1].children.map(b=>b.disabled),[false,false,true,false,true,false]);
assert.deepEqual(original[2].children[1].children.map(b=>b.disabled),[false,false,false,true,false,false]);
selectedQueueIds.add("b");
rows[1].voted=true;rows[1].votes=1;
renderQueue(rows,2);
assert.equal(queue.children[1],original[1]);
assert.equal(original[1].children[0].children[3].checked,true);
assert.equal(original[1].children[1].children[0].textContent,"Voted");
assert.equal(original[1].children[1].children[0].getAttribute("aria-pressed"),"true");
queuePlayingId="b";
renderQueue(rows,3);
assert.equal(original[1].dataset.expanded,"false");
assert.deepEqual(queue.children.map(row=>row.dataset.queueId),["b","a","c"]);
assert.deepEqual(queueState.map(row=>row.id),["a","b","c"]);
assert.equal(original[1].children[0].children[4].textContent,"02");
assert.deepEqual(original[1].children[1].children.map(b=>b.hidden),[false,true,false,false,true,false]);
assert.equal(original[2].children[1].children[4].disabled,true);
rows[1].voted=false;rows[1].votes=0;queuePlayingId=null;
renderQueue(rows,4);
assert.equal(original[1].children[1].children[0].getAttribute("aria-pressed"),"false");
assert.equal(original[1].children[1].children[1].hidden,false);
assert.equal(original[1].dataset.expanded,"false");
assert.deepEqual(queue.children.map(row=>row.dataset.queueId),["a","b","c"]);
assert.deepEqual(original[1].children[1].children.map(b=>b.getAttribute("data-entry-action")==="true"),[false,true,false,false,false,false]);
queueLimit=1;queuePlayingId="c";renderQueue(rows,5);
assert.deepEqual(queue.children.filter(row=>row.dataset.queueId).map(row=>row.dataset.queueId),["c","a"]);
assert.deepEqual(queueState.map(row=>row.id),["a","b","c"]);
queueLimit=100;renderQueue(rows,6);
assert.deepEqual(queue.children.map(row=>row.dataset.queueId),["c","a","b"]);
assert.equal(queue.children.filter(row=>row.dataset.queueId==="c").length,1);
"""
    result = subprocess.run([node, "-"], input=DOM + harness + render + checks,
                            text=True, capture_output=True, check=False, timeout=60)
    assert result.returncode == 0, result.stderr


def test_adaptive_queue_disclosure_css_contract():
    """Cheap served-page guard; real geometry and pointer events are covered below."""
    import portal

    page = portal._page().decode()
    collapsed = '#queuePanel #queue>.queue-item>.queue-row-inspect'
    active = '#queuePanel #queue>.queue-item[data-expanded="true"]>.queue-row-inspect'
    hover = '#queuePanel #queue:not([data-dragging="true"])>.queue-item:hover>.queue-row-inspect'
    focus = '#queuePanel #queue:not([data-dragging="true"])>.queue-item:focus-within:not(:has(.queue-select:focus))>.queue-row-inspect'
    assert collapsed + "{" in page
    hidden_rule = page.split(collapsed + "{", 1)[1].split("}", 1)[0]
    assert "display:none" in hidden_rule  # no implicit tracks even with additional links
    assert "grid-template-rows:0fr" in hidden_rule
    assert "visibility:hidden" in hidden_rule
    assert "opacity:0" in hidden_rule
    expanded_rule = page.split(active + "," + hover + "," + focus + "{", 1)
    assert len(expanded_rule) == 2
    declarations = expanded_rule[1].split("}", 1)[0]
    assert "display:grid" in declarations
    assert "grid-template-rows:1fr" in declarations
    assert "visibility:visible" in declarations
    assert "opacity:1" in declarations

def test_queue_contribution_dialog_has_single_toolbar_entry_and_explained_routes():
    from test_portal_pane_contract import _tree

    tree = _tree()
    assert tree.tags["openUploadEntry"] == "button"
    assert tree.attrs["openUploadEntry"]["aria-haspopup"] == "dialog"
    assert tree.attrs["openUploadEntry"]["aria-controls"] == "queueAddDialog"
    assert tree.tags["queueAddDialog"] == "dialog"
    assert "open" not in tree.attrs["queueAddDialog"]
    assert tree.attrs["queueAddDialog"]["aria-labelledby"] == "queueAddTitle"
    assert tree.attrs["queueAddDialog"]["aria-describedby"] == "queueAddIntro"
    for ident in ("openUploadEntry", "openFindEntry", "queueShareFolder"):
        assert "queueAddToolbar" in tree.ancestors[ident]
    for ident, target, description in (
        ("queueAddNext", "#uploadCard", "queueAddFilesHelp"),
        ("openLinkAcquisition", "#linkAcquisition", "queueAddLinkHelp"),
    ):
        assert tree.ids.count(ident) == 1
        assert "queueAddDialog" in tree.ancestors[ident]
        assert "queueAddToolbar" not in tree.ancestors[ident]
        assert tree.attrs[ident]["href"] == target
        assert tree.attrs[ident]["aria-describedby"] == description
        assert "queueAddDialog" in tree.ancestors[description]
    assert tree.ids.count("videoFile") == tree.ids.count("linkInput") == 1
    assert "hidden" in tree.attrs["queueShareFolder"]
    assert tree.attrs["queueAddCancel"]["type"] == "button"


def test_queue_contribution_dialog_actions_preserve_review_and_active_transfers():
    """Ring1: real production handlers against deterministic DOM/transfer fakes."""
    from portal_page_upload_js import JS as UPLOAD_JS

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; contribution dialog contract is unverified")
    start = JS.index('const linkShortcut=$("openLinkAcquisition");')
    controls = JS[start:JS.index('$("openFindEntry").addEventListener', start)]
    start = UPLOAD_JS.index("function chooseQueueUpload(){")
    upload = UPLOAD_JS[start:UPLOAD_JS.index("function recoverUnstartedCast(", start)]
    harness = r"""
const assert=require("node:assert/strict");
let stalePage=false,uploading=false,pendingUpload=null,batchFiles=null,quickCastIntent=true;
let ended=0,updates=0,errors=0,opens=0,closes=0,picks=0,prevented=0;
function control(extra={}){
  return {listeners:{},attrs:{},focused:false,
    addEventListener(name,fn){this.listeners[name]=fn},
    setAttribute(name,value){this.attrs[name]=value},
    focus(){this.focused=true},...extra};
}
const elements={
  openUploadEntry:control(),queueAddCancel:control(),queueAddNext:control(),
  openLinkAcquisition:control(),homeUpload:control(),linkInput:control(),
  linkAcquisition:control({hidden:true}),uploadQueue:control({checked:false}),
  videoFile:control({files:[],click(){picks++}}),
  queueAddDialog:control({open:false,showModal(){assert(!this.open);this.open=true;opens++},
    close(){assert(this.open);this.open=false;closes++}})
};
const $=id=>elements[id],endQuickCastFlow=()=>ended++,
  updateUploadControls=()=>updates++,showError=()=>errors++;
const fire=id=>elements[id].listeners.click({preventDefault(){prevented++}});
"""
    checks = r"""
fire("openUploadEntry");fire("openUploadEntry");
assert.equal(opens,1);assert(elements.queueAddDialog.open);
assert.equal(ended,0);assert.equal(picks,0);assert(quickCastIntent);
fire("queueAddCancel");assert.equal(closes,1);
assert(!elements.queueAddDialog.open);assert.equal(updates,0);
fire("openUploadEntry");fire("openLinkAcquisition");
assert(!elements.queueAddDialog.open);assert(!elements.linkAcquisition.hidden);
assert(elements.linkInput.focused);assert.equal(ended,0);assert.equal(picks,0);
fire("openUploadEntry");fire("queueAddNext");
assert(!elements.queueAddDialog.open);assert(elements.uploadQueue.checked);
assert(!quickCastIntent);assert.equal(picks,1);assert.equal(updates,1);
const selected=[{name:"review.mp4"}];elements.videoFile.files=selected;
elements.uploadQueue.checked=false;quickCastIntent=true;
fire("openUploadEntry");fire("queueAddNext");
assert.equal(elements.videoFile.files,selected);assert.equal(picks,1);
assert(elements.uploadQueue.checked);assert(!quickCastIntent);
for(const mode of ["uploading","pending","batch"]){
  uploading=mode==="uploading";pendingUpload=mode==="pending"?{}:null;
  batchFiles=mode==="batch"?[]:null;
  elements.uploadQueue.checked=false;quickCastIntent=true;
  fire("openUploadEntry");fire("queueAddNext");
  assert(!elements.queueAddDialog.open);assert(!elements.uploadQueue.checked);
  assert(quickCastIntent);assert.equal(elements.videoFile.files,selected);
}
assert.equal(errors,3);assert.equal(prevented,3);assert.equal(ended,2);
assert.equal(updates,2);assert.equal(picks,1);
stalePage=true;const previousOpens=opens;fire("openUploadEntry");
assert.equal(opens,previousOpens);assert(!elements.queueAddDialog.open);
"""
    result = subprocess.run([node, "-"], input=harness + controls + upload + checks,
                            text=True, capture_output=True, check=False, timeout=30)
    assert result.returncode == 0, result.stderr


def test_queue_dialog_defers_silent_roll_but_releases_incompatible_build_recovery():
    """Ring1: top-layer focus and reload fences, with virtual timers and real handlers."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; chooser rollover contract is unverified")
    start = JS.index("function showUpdateNotice(){")
    lifecycle = JS[start:JS.index("const clientHeaders=", start)]
    harness = r"""
const assert=require("node:assert/strict");
const PAGE_BUILD="old",CLIENT_SCHEMA=1,PAGE_PANES={"*":"shared"};
let stalePage=false,uploading=false,casting=false,reloads=0,focuses=0,closes=0,drafts=false;
const watches=[],cleared=[],timers=[];
const setInterval=fn=>{watches.push(fn);return watches.length},
  clearInterval=id=>cleared.push(id),setTimeout=fn=>timers.push(fn);
const dialog={open:true,close(){assert(this.open);this.open=false;closes++}};
const files={files:[]},opener={disabled:false};
const elements={queueAddDialog:dialog,videoFile:files,openUploadEntry:opener,
  updateNotice:{hidden:true,querySelector(){return null}},login:{hidden:false},
  reloadNow:{addEventListener(){},focus(){if(!dialog.open)focuses++}},
  dashboard:{getAttribute(){return "queuePanel"}}};
const document={getElementById:id=>elements[id]},location={reload(){reloads++}},
  sessionStorage={setItem(){}},window={scHasDrafts:()=>drafts},roomEvents={stop(){}};
function stopPlayhead(){}
function syncRemoteWakeLock(){}
"""
    checks = r"""
rollSilently();
assert.equal(reloads,0);assert(dialog.open);assert.equal(watches.length,1);
watches[0]();assert.equal(reloads,0);assert(!opener.disabled);
dialog.close();watches[0]();assert.equal(reloads,1);assert.deepEqual(cleared,[1]);
timers[0]();assert(elements.updateNotice.hidden);
// A changed build cannot wait behind a top-layer chooser when recovery is required.
dialog.open=true;const selection=[{name:"draft.mp4"}];files.files=selection;
uploading=true;drafts=true;showUpdateNotice();
assert.equal(closes,2);assert(!dialog.open);assert(opener.disabled);
assert.equal(focuses,1);assert(!elements.updateNotice.hidden);
assert.equal(reloads,1);assert.equal(files.files,selection);
assert.equal(watches.length,2);showUpdateNotice();assert.equal(watches.length,2);
uploading=false;watches[1]();assert.equal(reloads,1);
files.files=[];watches[1]();assert.equal(reloads,1);
drafts=false;watches[1]();assert.equal(reloads,2);assert.deepEqual(cleared,[1,2]);
"""
    result = subprocess.run([node, "-"], input=harness + lifecycle + checks,
                            text=True, capture_output=True, check=False, timeout=30)
    assert result.returncode == 0, result.stderr
    # A confirmed incompatible update can arrive while a silent roll is waiting.
    # Its recovery owns the reload; the earlier timer must not reload or rewrite the notice.
    overlap = r"""
rollSilently();assert.equal(watches.length,1);assert.equal(reloads,0);
files.files=[{name:"draft.mp4"}];showUpdateNotice();
assert(!dialog.open);assert(opener.disabled);assert.equal(focuses,1);
assert.equal(watches.length,2);assert.equal(reloads,0);
watches[0]();assert.deepEqual(cleared,[1]);assert.equal(reloads,0);
timers[0]();assert.equal(focuses,1);
files.files=[];watches[1]();assert.equal(reloads,1);assert.deepEqual(cleared,[1,2]);
rollSilently();assert.equal(reloads,1);assert.equal(watches.length,2);
"""
    result = subprocess.run([node, "-"], input=harness + lifecycle + overlap,
                            text=True, capture_output=True, check=False, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("executable", ["node", "node.exe", r"C:\Program Files\nodejs\node.exe"])
@pytest.mark.parametrize("mode", ["-", "-e"])
def test_windows_node_fixture_accepts_absolute_executable_and_preserves_utf8(executable, mode):
    from pathlib import Path

    from conftest import _run_node_from_file

    source = "console.log('arrow \u2192');"
    calls = []

    def run(argv, **kwargs):
        assert argv[0] == executable
        assert Path(argv[1]).read_text(encoding="utf-8") == source
        assert kwargs["encoding"] == "utf-8"
        assert kwargs["stdin"] == subprocess.DEVNULL
        assert "input" not in kwargs
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "arrow \u2192", "")

    args = [executable, "-","arg"] if mode == "-" else [executable, "-e", source]
    options = {"input": source} if mode == "-" else {}
    result = _run_node_from_file(run, args, text=True, **options)
    assert result.stdout == "arrow \u2192"
    assert len(calls) == 1
    assert calls[0][2:] == (["arg"] if mode == "-" else [])
    assert not Path(calls[0][1]).exists()


@pytest.mark.parametrize(("asked", "given"), [(30, 120), (600, 600), (None, None)])
def test_windows_node_fixture_only_lengthens_a_hang_guard(asked, given):
    from conftest import _run_node_from_file

    seen = []

    def run(argv, **kwargs):
        seen.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess(argv, 0)

    _run_node_from_file(run, ["node", "-e", "0"], timeout=asked)
    assert seen == [given]


def test_windows_node_fixture_does_not_rewrite_other_programs():
    from conftest import _run_node_from_file

    args = [r"C:\tools\python.exe", "-"]
    seen = []

    def run(argv, **kwargs):
        seen.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0)

    _run_node_from_file(run, args, input="print(1)", text=True)
    assert seen == [(args, {"input": "print(1)", "text": True})]


def test_upload_recovery_does_not_clear_room_announcements():
    """Run real restoration and finish code; a review is not an upload batch."""
    from portal_page_upload_js import JS as upload

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; upload recovery contract is unverified")
    restore = upload[upload.index("async function restoreUpload()"):
                     upload.index("function updateUploadControls()")]
    finish = upload[upload.index("function finishUpload("):
                    upload.index("async function discardUpload()")]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="session",uploading=false,pendingUpload=null,batchFiles=null,cancelUpload=false;
let records=[],announcements=[],updates=0;
function updateUploadControls(){updates++}
function uploadStorage(){return Promise.resolve(records)}
function validSavedUpload(record){return !!record&&record.valid===true}
function endQuickCastFlow(){}
function announceBatch(files,from){announcements.push([files,from])}
function uploadRequest(){throw Error("Unexpected host request during empty scan")}
// These branches must be unreachable for an empty or invalid recovery scan.
function initialUploadChunkSize(){throw Error("Unexpected chunk sizing")}
function monitorText(){throw Error("Unexpected transfer monitor mutation")}
function recoverFullQueueUpload(){throw Error("Unexpected delivery recovery")}
function refresh(){throw Error("Unexpected refresh")}
function resetUploadBatch(){throw Error("Unexpected batch reset")}
function savedUploadMatchesStatus(){throw Error("Unexpected saved status check")}
function savedUploadReceipt(){throw Error("Unexpected saved receipt check")}
function setLocalUploads(){throw Error("Unexpected local upload mutation")}
function transferEvent(){throw Error("Unexpected transfer event")}
function transferView(){throw Error("Unexpected transfer view mutation")}
function validUploadChunkSize(){throw Error("Unexpected chunk validation")}
"""
    checks = r"""
(async()=>{
  for(const value of [[],null,[null,{valid:false}]]){
    records=value;await restoreUpload();
    assert.equal(uploading,false);assert.deepEqual(announcements,[]);
  }
  assert.equal(updates,6);
  // A genuine finished/cancelled batch retains its existing cleanup.
  uploading=true;finishUpload();
  assert.deepEqual(announcements,[[[],0]]);
  // Do not clear while a confirmed multi-file batch is still in progress.
  batchFiles=[{name:"accepted.mp4"}];uploading=true;finishUpload();
  assert.deepEqual(announcements,[[[],0]]);
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run([node, "-"], input=harness + restore + finish + checks,
                            text=True, capture_output=True, check=False, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("outcome,expected_stage,retained", [
    ("accepted", "ready", False),
    ("not_queued", "failed", True),
    ("queue_error", "uncertain", True),
    ("checkpoint_rejected", "uncertain", True),
    ("checkpoint_error", "uncertain", True),
    ("revoked", "cancelled", False),
    ("closing", "cancelled", True),
])
def test_peer_copy_intent_survives_until_confirmed_delivery(tmp_path, outcome, expected_stage, retained):
    import pending_copies
    from test_pending_copies import Host

    host = Host(tmp_path)
    key = "qh:" + "a" * 32
    path = "/cache/film.mkv"
    delivery_calls = []
    enqueue_calls = []

    def enqueue(item, *_args, **_kwargs):
        enqueue_calls.append(item)
        assert [row["key"] for row in pending_copies.load(tmp_path)] == [key]
        if outcome == "queue_error":
            raise RuntimeError("fixture queue failure")
        if outcome != "not_queued":
            host.queue.append(item)

    def checkpoint(item):
        delivery_calls.append((item, [row["key"] for row in pending_copies.load(tmp_path)]))
        if outcome == "checkpoint_error":
            raise RuntimeError("fixture checkpoint failure")
        return outcome != "checkpoint_rejected"

    host._portal_enqueue_contributed = enqueue
    host.on_queue_delivery = checkpoint
    host._portal_fetch_remote(key, "Alex", "guest")
    assert [row["key"] for row in pending_copies.load(tmp_path)] == [key]
    if outcome == "revoked":
        host._portal.server.session_key_active = lambda _key: False
    elif outcome == "closing":
        host._closing = True
    host.done(path)
    receipt, = host._portal_copy_status()
    assert receipt["stage"] == expected_stage
    assert [row["key"] for row in pending_copies.load(tmp_path)] == ([key] if retained else [])
    assert enqueue_calls == ([] if outcome in {"revoked", "closing"} else [path])
    assert delivery_calls == ([(path, [key])] if outcome in {
        "accepted", "checkpoint_rejected", "checkpoint_error"} else [])
    assert not host._portal_fetching
    assert host.now_playing is None


@pytest.mark.parametrize("case", ["complete", "incomplete", "corrupt", "cancel", "publish_failure"])
def test_peer_copy_restart_reuses_only_verified_complete_partial(tmp_path, monkeypatch, case):
    import fingerprint
    import house_fetch as hf

    data = b"fixture media bytes"
    source = tmp_path / "source"
    source.write_bytes(data)
    key = fingerprint.quick_hash(source)
    final = hf.cache_path(tmp_path, key, ".bin")
    part = final.with_name(final.name + ".part")
    initial = {"incomplete": data[:-1], "corrupt": b"x" * len(data)}.get(case, data)
    part.write_bytes(initial)
    calls, stopped = [], []

    def offline(*args, **kwargs):
        calls.append("network")
        raise hf.FetchError("fixture peer offline")

    if case == "cancel":
        real_hash = fingerprint.quick_hash

        def hash_then_cancel(path):
            result = real_hash(path)
            stopped.append(True)
            return result

        monkeypatch.setattr(fingerprint, "quick_hash", hash_then_cancel)
    if case == "publish_failure":
        def fail_publish(*args, **kwargs):
            raise OSError("fixture atomic promotion failure")

        monkeypatch.setattr(hf.store, "promote_file", fail_publish)

    def fetch():
        return hf.fetch("http://127.0.0.1:80/", key, tmp_path,
                        connect=offline, min_free=0, cancelled=lambda: bool(stopped))

    if case == "complete":
        assert fetch() == final
        assert final.read_bytes() == data and not part.exists()
    else:
        message = {"cancel": "Cancelled", "publish_failure": "could not be saved"}.get(case, "offline")
        with pytest.raises(hf.FetchError, match=message):
            fetch()
        assert not final.exists() and part.read_bytes() == initial
    assert calls == (["network"] if case in {"incomplete", "corrupt"} else [])


def test_quick_cast_admission_does_not_wait_for_optional_duration_and_bounds_probe():
    """Virtual time and deferred promises: no receiver, browser or network."""
    from portal_page_upload_js import JS as upload

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; fast cast admission unverified")
    probe = upload[upload.index("const SC_PROBE_BUDGET_MS="):
                   upload.index("// Redeem through the authorised")]
    start = upload.index("async function prepareUploadAdmission(")
    prepare = upload[start:upload.index("async function matchesPendingFile(", start)]
    harness = r"""
const assert=require("node:assert/strict"),KEY="qh:"+"a".repeat(32);
let now=0,csrf="token",cancelUpload=false,clientHeaders={},fetches=[],hashes=[],timers=[];
const performance={now:()=>now};
const setTimeout=(fn,delay)=>{timers.push(delay);return timers.length};
const clearTimeout=()=>{};
function monitorText(){}
const MAX_UPLOAD_CHUNK_BYTES=8*1024*1024;
let metadataResolve,fpResolve,hashResolve,fetchResolve;
const lengthFor=()=>new Promise(r=>{metadataResolve=r});
const firstChunkHash=()=>new Promise(r=>{fpResolve=r});
const scQuickKey=(file,options)=>{hashes.push(options.timeoutMs);return new Promise(r=>{hashResolve=r})};
function fetch(url,options){fetches.push({url,options});return new Promise(r=>{fetchResolve=r})}
const file={size:1000,name:"movie.mkv"};
const flush=async()=>{for(let n=0;n<8;n++)await Promise.resolve()};
const reply={ok:true,json:async()=>({ok:true,status:"have",tier:"cache",key:KEY})};
"""
    checks = r"""
(async()=>{
  let done=false;
  const admission=prepareUploadAdmission(file,"token",true).then(v=>{done=true;return v});
  assert.equal(typeof fpResolve,"function");assert.equal(typeof hashResolve,"function");
  assert.deepEqual(hashes,[1500]); // both identity operations started concurrently
  fpResolve("fingerprint");
  now=1000;hashResolve(KEY);await flush();
  assert.equal(fetches.length,1);assert.deepEqual(timers,[500]);
  fetchResolve(reply);await flush();
  assert.equal(done,true,"unresolved metadata must not gate admission");
  assert.deepEqual(await admission,{fingerprint:"fingerprint",hit:{tier:"cache",key:KEY},duration:null});
  metadataResolve(120);
  // A known duration is preserved; exhausted optional probe budget skips network.
  now=2000;const next=prepareUploadAdmission(file,"token",true);
  metadataResolve(90);fpResolve("fp2");now=3500;hashResolve(KEY);
  assert.deepEqual(await next,{fingerprint:"fp2",hit:null,duration:90});
  assert.equal(fetches.length,1);
  // Regular queue lookup retains its existing full hash allowance.
  const queued=probeAlreadyHave(file,"token",false);
  assert.equal(hashes.at(-1),20000);
  hashResolve(KEY);await flush();assert.equal(timers.at(-1),1500);
  csrf="replaced";fetchResolve(reply);assert.equal(await queued,null);
  const cancelled=probeAlreadyHave(file,"replaced",true);
  cancelUpload=true;hashResolve(KEY);assert.equal(await cancelled,null);
  assert.equal(fetches.length,2);
  console.log("ok");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    result = subprocess.run([node, "-"], input=harness + probe + prepare + checks,
                            text=True, capture_output=True, check=False, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_quick_cast_warms_local_identity_before_confirmation_and_reuses_only_matching_file():
    """Drive the actual target branch and admission with deferred local/remote work."""
    from portal_page_upload_js import JS as upload

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; quick cast warm path unverified")
    probe = upload[upload.index("const SC_PROBE_BUDGET_MS="):
                   upload.index("// Redeem through the authorised")]
    start = upload.index("function warmQuickCastIdentity(")
    prepare = upload[start:upload.index("async function matchesPendingFile(", start)]
    start = upload.index('const queueIntent=pendingUpload?.queueOnly??$("uploadQueue").checked;')
    target = upload[start:upload.index("batchFiles=selected;", start)]
    harness = r"""
const assert=require("node:assert/strict"),KEY="qh:"+"a".repeat(32);
const MAX_UPLOAD_CHUNK_BYTES=8*1024*1024, file={name:"film.mkv",size:1000};
let csrf="token",session="token",cancelUpload=false,clientHeaders={},pendingUpload=null;
let selected=[file],quickCastFlow=true,batchCastTarget=null,batchCastTargetName=null,quickCastTarget="";
const json={},queueBox={checked:false},$=()=>queueBox;
let events=[],targetResolve,agreeResolve,fpResolve,hashResolve,fetchCount=0;
const lengthFor=()=>Promise.resolve(42);
const firstChunkHash=f=>{events.push(["fingerprint",f]);return new Promise(r=>{fpResolve=r})};
const scQuickKey=(f,opts)=>{events.push(["hash",f,opts.timeoutMs]);return new Promise(r=>{hashResolve=r})};
function monitorText(){} function showError(){}
function uploadRequest(method,path){assert.equal(path,"/api/uploads/target");events.push(["target"]);return new Promise(r=>{targetResolve=r})}
function askCast(receiver){events.push(["confirm",receiver]);return new Promise(r=>{agreeResolve=r})}
async function fetch(url){fetchCount++;assert.equal(url,"/api/uploads/probe");return {ok:true,json:async()=>({status:"have",tier:"cache",key:KEY})}}
const flush=async()=>{for(let n=0;n<8;n++)await Promise.resolve()};
const receiver={receiver:"TV",target_id:"a".repeat(64),active:false};
"""
    checks = r"""
(async()=>{
  const confirming=targetStage();
  assert.deepEqual(events,[["fingerprint",file],["hash",file,1500],["target"]]);
  fpResolve("fp");hashResolve(KEY);targetResolve(receiver);await flush();
  assert.equal(events.at(-1)[0],"confirm");assert.equal(fetchCount,0);
  agreeResolve(true);const warm=await confirming;
  assert.equal(batchCastTarget,receiver.target_id);
  assert.deepEqual(await prepareUploadAdmission(file,session,true,warm),
    {fingerprint:"fp",hit:{tier:"cache",key:KEY},duration:42});
  assert.equal(events.filter(e=>e[0]==="fingerprint"||e[0]==="hash").length,2);
  assert.equal(fetchCount,1);
  // A different File or session cannot use the previous local result.
  const other={...file};
  const changed=prepareUploadAdmission(other,session,true,warm);
  fpResolve("other");hashResolve(KEY);assert.equal((await changed).fingerprint,"other");
  csrf=session="new";const changedSession=prepareUploadAdmission(file,session,true,warm);
  fpResolve("new");hashResolve(KEY);assert.equal((await changedSession).fingerprint,"new");
  const before=fetchCount;
  const declined=targetStage();fpResolve("discarded");hashResolve(KEY);
  targetResolve(receiver);await flush();agreeResolve(false);assert.equal(await declined,undefined);
  assert.equal(queueBox.checked,true);assert.equal(fetchCount,before);
  queueBox.checked=false;
  const stale=targetStage();fpResolve("stale");hashResolve(KEY);
  targetResolve(receiver);await flush();csrf="replaced";agreeResolve(true);
  assert.equal(await stale,undefined);assert.equal(fetchCount,before);
  // Ordinary queue additions do not pre-read a cast identity or resolve a TV.
  session=csrf;queueBox.checked=true;const count=events.length;
  assert.equal(await targetStage(),null);assert.equal(events.length,count);
  console.log("ok");
})().catch(e=>{console.error(e);process.exitCode=1});
"""
    stage = "async function targetStage(){let warmIdentity=null;\n" + target + "\nreturn warmIdentity;}\n"
    result = subprocess.run([node, "-"], input=harness + probe + prepare + stage + checks,
                            text=True, capture_output=True, check=False, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_early_cast_index_receipt_recovers_only_existing_owner_bound_source():
    from threading import Lock
    from types import SimpleNamespace

    from portal import _PortalHTTPServer

    source_id = "s" * 32
    calls = []
    alive = {("owner", source_id): object()}

    def get(owner, ident):
        calls.append((owner, ident))
        return alive.get((owner, ident))

    server = SimpleNamespace(
        _session_key=lambda token: token, _upload_index_lock=Lock(),
        _upload_indexes={"upload": source_id}, browser_ranges=SimpleNamespace(get=get),
    )
    base = {"queue_only": False, "early_cast_state": "requested", "received": 3, "size": 9}
    include = _PortalHTTPServer.include_upload_index

    for stage in ("requested", "active"):
        receipt = {**base, "early_cast_state": stage}
        include(server, "owner", "upload", receipt)
        assert receipt["index_source"] == source_id
    assert calls == [("owner", source_id)] * 2
    for override in ({"queue_only": True}, {"early_cast_state": "idle"},
                     {"early_cast_state": "declined"}, {"received": 9}):
        receipt = {**base, **override}
        include(server, "owner", "upload", receipt)
        assert "index_source" not in receipt
    assert len(calls) == 2
    receipt = dict(base)
    include(server, "other", "upload", receipt)
    assert "index_source" not in receipt
    alive.clear()
    include(server, "owner", "upload", receipt)
    assert "index_source" not in receipt
    include(server, "owner", "missing", receipt)
    assert "index_source" not in receipt
    assert server._upload_indexes == {"upload": source_id}


def test_browser_resumes_decoder_range_worker_before_next_chunk_without_duplicates():
    from portal_page_upload_js import JS as upload

    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; range source recovery unverified")
    start = upload.index("let indexSource=null;")
    block = upload[start:upload.index("const offset=state.received", start)]
    harness = r"""
const assert=require("node:assert/strict"),file={size:9},token="a".repeat(32);
let csrf="session",session=csrf,cancelUpload=false,started=[],events=[];
function runBrowserRangeSource(f,id,signal){
  started.push({f,id,signal});events.push("range");
  return Promise.resolve();
}
function transferEvent(){}
function resume(state,next){
""" + block + r"""
  events.push("chunk");
  serveIndex(next);serveIndex(next);
  break;
}
}finally{indexSource?.abort()}
}
const receipt={received:3,index_source:token};
resume(receipt,receipt);
assert.deepEqual(events,["range","chunk"]);
assert.equal(started.length,1);
assert.equal(started[0].f,file);assert.equal(started[0].id,token);
assert.equal(started[0].signal.aborted,true);
events=[];resume({received:3},receipt);
assert.deepEqual(events,["chunk","range"]);
assert.equal(started.length,2);
for(const invalid of [{...receipt,index_source:"bad"}, {...receipt,queue_only:true}, {...receipt,received:9}]){
  resume(invalid,invalid);
  assert.equal(started.length,2);
}
csrf="replaced";resume(receipt,receipt);assert.equal(started.length,2);
csrf=session;cancelUpload=true;resume(receipt,receipt);assert.equal(started.length,2);
console.log("ok");
"""
    result = subprocess.run([node, "-"], input=harness, text=True, capture_output=True,
                            check=False, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_smartfind_starts_both_provider_requests_without_waiting_for_local_or_other_provider():
    """Use actual submit/listener/drain prefixes with unresolved network promises."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; SmartFind fan-out unverified")
    def excerpt(start, end, offset=0):
        pos = JS.index(start, offset)
        return JS[pos:JS.index(end, pos)]

    submit = excerpt("  function submitFind(){", "  if(form)form.addEventListener")
    yt = JS.index('const input=$("findInput"),search=$("youtubeSearch")')
    mag = JS.index('const input=$("findInput"),button=$("magnetSearch")')
    # Includes the page's own More-button reset and result invalidation, not stand-ins.
    youtube_request = excerpt("  function showMore(label,busy){", "  async function drain(){", yt)
    magnet_request = excerpt("  function request(){", "  const groupOpen=", mag)
    yt_listeners = excerpt('  search.addEventListener("click",()=>request());', "\n})();", yt)
    mag_listeners = excerpt('  input.addEventListener("input",invalidate);', "\n})();", mag)
    harness = r"""
const assert=require("node:assert/strict"),events=[],calls=[],listeners={};
let csrf="paired",youtubeSearchBusy=false;
const linkCapabilities={youtube_search:true,magnet_search:true};
const input={value:"Example title",focus(){},addEventListener(type,fn){(listeners[type]??=[]).push(fn)},
  dispatchEvent(e){events.push(e.type);for(const fn of listeners[e.type]||[])fn(e)}};
const button=input,search=input,panel={},status={},out={replaceChildren(){}},moreButton={hidden:true};
const $=()=>({textContent:"Unavailable"});
function run(){calls.push("local");return new Promise(()=>{})}
function initYoutube(){
  let generation=0,pending=null,paging=null;
  function drain(){if(!pending)return;calls.push("youtube:"+pending.q);return new Promise(()=>{})}
"""
    middle = r"""
}
function initMagnets(){
  let generation=0,pending=null,busy=false,shownQuery="",shownSession="",staleNote="",searchNote="";
  let kindOverride="",progressBox=null;
  const rows=new Map(),progressRows=new Map();
  function applyKind(){}
  function syncKindSession(){}
  function invalidate(){generation++;pending=null}
  function forget(){}
  function drain(){if(!pending)return;calls.push("magnets:"+pending.q);return new Promise(()=>{})}
"""
    checks = r"""
}
initYoutube();initMagnets();
assert.deepEqual(calls,[]);
submitFind();assert.deepEqual(calls,["youtube:Example title","magnets:Example title","local"]);
moreButton.hidden=false;  // a previous search offered a further page
calls.length=0;input.value="Another title";submitFind();assert.equal(moreButton.hidden,true);
assert.deepEqual(calls,["youtube:Another title","magnets:Another title","local"]);
calls.length=0;linkCapabilities.youtube_search=false;submitFind();
assert.deepEqual(calls,["magnets:Another title","local"]);
calls.length=0;input.value="artist:local";submitFind();
assert.deepEqual(calls,["local"]);
calls.length=0;input.value="Example title";csrf="";submitFind();
assert.deepEqual(calls,["local"]);
console.log("ok");
"""
    result = subprocess.run([node, "-"], input=submit + harness + youtube_request + yt_listeners
                            + middle + magnet_request + mag_listeners + checks,
                            text=True, capture_output=True, check=False, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.parametrize("mode", ["both", "archive_error", "cancel"])
def test_magnet_catalogues_run_concurrently_and_keep_independent_results(monkeypatch, mode):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    import task_runtime

    # All configured adapters must enter before any returns. No external I/O.
    barrier = threading.Barrier(3, timeout=2)
    seen, health = [], []
    revoked = threading.Event()
    duplicate = "a" * 40
    unique = "b" * 40
    book_hash = "c" * 40

    def web(launcher, curl, text, cancelled, deadline):
        seen.append("webtorrent")
        barrier.wait()
        if mode == "cancel":
            revoked.set()
        return [{"id": duplicate, "source": "webtorrent"}]

    def archive(launcher, curl, text, cancelled, deadline):
        seen.append("archive")
        barrier.wait()
        if mode == "archive_error":
            raise links.LinkError(502, "unavailable")
        return [{"id": duplicate, "source": "archive"}, {"id": unique, "source": "archive"}]

    def books(launcher, curl, text, cancelled, deadline):
        seen.append("archive_texts")
        barrier.wait()
        return [{"id": book_hash, "source": "Internet Archive books", "kind": "book"}]

    class Registry:
        def ready(self, provider):
            return True

        def record(self, provider, *, success):
            health.append((provider, success))

    class Runtime:
        def __init__(self, pool):
            self.pool = pool

        def scope(self, deadline):
            return task_runtime.Scope(deadline)

        def submit(self, lane, scope, fn):
            assert lane == "catalogue"
            return self.pool.submit(fn, scope)

    monkeypatch.setattr(links, "_webtorrent_results", web)
    monkeypatch.setattr(links, "_archive_search_results", archive)
    monkeypatch.setattr(links, "_archive_texts_search_results", books)
    with ThreadPoolExecutor(max_workers=3) as pool:
        monkeypatch.setattr(task_runtime, "shared", lambda: Runtime(pool))
        if mode == "cancel":
            with pytest.raises(links.LinkError) as error:
                links._archive_search_command("launcher", "curl", "Sintel", revoked.is_set,
                                              registry=Registry())
            assert error.value.status == 403
            assert not health
        else:
            rows = links._archive_search_command("launcher", "curl", "Sintel", revoked.is_set,
                                                 registry=Registry())
            assert rows[0] == {"id": duplicate, "source": "webtorrent"}
            assert [row["id"] for row in rows] == (
                [duplicate, book_hash] if mode == "archive_error" else [duplicate, unique, book_hash])
            assert health == [("webtorrent", True), ("archive", mode == "both"), ("archive_texts", True)]
            payload = links.magnet_search_response(rows)
            assert payload["results"] == rows
            assert payload.get("unavailable_sources", []) == (
                ["archive"] if mode == "archive_error" else [])
            assert links.magnet_search_response(list(rows)) == {"results": list(rows)}
    assert sorted(seen) == ["archive", "archive_texts", "webtorrent"]
    assert links._MAGNET_SEARCH_SLOT.acquire(blocking=False)
    links._MAGNET_SEARCH_SLOT.release()


def test_smartfind_repeat_preserves_magnet_rows_only_for_same_query_and_session():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; Find refresh identity unverified")
    start = JS.index("  const rows=new Map(),groupItems=new Map();let shownQuery=", JS.index('const input=$("findInput"),button=$("magnetSearch")'))
    source = JS[start:JS.index("  const groupOpen=", start)]
    harness = r"""
const assert=require("node:assert/strict");
let csrf="paired",generation=0,pending=null,busy=false,staleNote="";
let activeMagnetController=null,progressBox=null;const progressRows=new Map();
const input={value:"Sintel",focus(){}},panel={hidden:false},status={textContent:""};
const out={clears:0,replaceChildren(){this.clears++}};
const linkCapabilities={magnet_search:true};
const $=()=>({textContent:"Unavailable"});
const requests=[];
function drain(){requests.push(pending);pending=null}
function applyKind(){status.textContent="Existing results. "+staleNote}
function clearOnlineOffers(){}
"""
    checks = r"""
const row={requestId:"same-request"};
function seed(){
  shownQuery=input.value.trim();shownSession=csrf;rows.set("hash",row);
  groupItems.set("film",{open:false});panel.hidden=false;
}
seed();
pending={old:true};
invalidate({type:"sc-find-submit"});
assert.equal(generation,1);assert.equal(pending,null);
assert.equal(out.clears,0);assert.equal(rows.get("hash"),row);
assert.equal(panel.hidden,false);
request();
assert.equal(requests.length,1);assert.equal(requests[0].generation,2);
assert.equal(rows.get("hash"),row);assert.equal(groupItems.get("film").open,false);
assert.equal(out.clears,0);
linkCapabilities.magnet_search=false;request();
assert.equal(requests.length,2);assert.equal(requests[1].q,"Sintel");assert.equal(rows.get("hash"),row);
csrf="replacement";request();
assert.equal(rows.size,0);assert.equal(groupItems.size,0);assert.equal(out.clears,1);
assert.equal(requests.length,3);assert.equal(requests[2].session,"replacement");
seed();input.value="Other title";invalidate({type:"sc-find-submit"});
assert.equal(rows.size,0);assert.equal(panel.hidden,true);
seed();invalidate({type:"input"});assert.equal(rows.size,0);
seed();csrf="";request();assert.equal(rows.size,0);assert.equal(panel.hidden,true);
console.log("ok");
"""
    result = subprocess.run([node, "-"], input=harness + source + checks,
                            text=True, capture_output=True, check=False, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_magnet_filter_preserves_pending_search_feedback():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; Find progress feedback unverified")
    start = JS.index("  function paintMagnetSummary(", JS.index('const input=$("findInput"),button=$("magnetSearch")'))
    source = JS[start:JS.index('  input.addEventListener("sc-find-kind"', start)]
    harness = r"""
const assert=require("node:assert/strict");
let kindFilter="",lastStatus="3 compatible open torrents.",staleNote="",searchNote="";
const status={textContent:""};
const groups=[{dataset:{kind:"film"},hidden:false,querySelectorAll:()=>[{},{}]},
  {dataset:{kind:"music"},hidden:false,querySelectorAll:()=>[{}]}];
const out={querySelectorAll:s=>s===".find-group"?groups:[{},{},{}]};
const applyWorkKind=()=>{}; // work-identity sections are outside this slice
const $=()=>null,magnetIncomplete=false,progressBox=null,progressRows=new Map();
"""
    checks = r"""
searchNote="Searching trusted open-media sources…";
kindFilter="film";applyKind();
assert.equal(status.textContent,searchNote+" Showing 2 of 3 previous results.");
assert.equal(groups[1].hidden,true);
kindFilter="book";applyKind();
assert.equal(status.textContent,searchNote+" Showing 0 of 3 previous results.");
searchNote="Waiting for the previous search…";kindFilter="";applyKind();
assert.equal(status.textContent,searchNote+" Showing 3 of 3 previous results.");
staleNote="Seed counts could not be refreshed.";applyKind();
assert.ok(status.textContent.includes(staleNote));
assert.ok(status.textContent.startsWith(searchNote));
searchNote="";staleNote="";kindFilter="film";applyKind();
assert.equal(status.textContent,"2 of 3 open torrents match this filter.");
kindFilter="";applyKind();assert.equal(status.textContent,lastStatus);
staleNote="Previous counts.";applyKind();
assert.equal(status.textContent,lastStatus+" "+staleNote);
out.querySelectorAll=()=>[];searchNote="Searching open torrents…";staleNote="";
applyKind();assert.equal(status.textContent,searchNote);
console.log("ok");
"""
    result = subprocess.run([node, "-"], input=harness + source + checks,
                            text=True, capture_output=True, check=False, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_partial_magnet_coverage_warning_survives_filter_changes():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; partial Find feedback unverified")
    start = JS.index("  function coverageNote(response){")
    note = JS[start:JS.index("  async function drain(){", start)]
    start = JS.index("  function paintMagnetSummary(", JS.index('const input=$("findInput"),button=$("magnetSearch")'))
    apply_kind = JS[start:JS.index('  input.addEventListener("sc-find-kind"', start)]
    harness = r"""
const assert=require("node:assert/strict");
let kindFilter="",lastStatus="3 compatible open torrents.",staleNote="",searchNote="";
const status={textContent:""};
const groups=[{dataset:{kind:"film"},hidden:false,querySelectorAll:()=>[{},{}]},
  {dataset:{kind:"music"},hidden:false,querySelectorAll:()=>[{}]}];
const out={querySelectorAll:s=>s===".find-group"?groups:[{},{},{}]};
const applyWorkKind=()=>{}; // work-identity sections are outside this slice
const $=()=>null,magnetIncomplete=false,progressBox=null,progressRows=new Map();
"""
    checks = r"""
assert.equal(coverageNote({}),"");
assert.equal(coverageNote({unavailable_sources:"archive"}),"");
assert.equal(coverageNote({unavailable_sources:["unknown"]}),"");
staleNote=coverageNote({unavailable_sources:["archive","archive","unknown"]});
assert.equal(staleNote,"Incomplete search: Internet Archive unavailable. Other sources may have more results.");
applyKind();assert.ok(status.textContent.endsWith(staleNote));
kindFilter="film";applyKind();assert.ok(status.textContent.startsWith("2 of 3"));
assert.ok(status.textContent.endsWith(staleNote));
kindFilter="book";applyKind();assert.ok(status.textContent.endsWith(staleNote));
searchNote="Searching…";applyKind();assert.ok(status.textContent.endsWith(staleNote));
assert.match(coverageNote({unavailable_sources:["archive","webtorrent"]}),/Internet Archive and WebTorrent/);
searchNote="";staleNote=coverageNote({unavailable_sources:[]});kindFilter="";
applyKind();assert.equal(status.textContent,lastStatus);
console.log("ok");
"""
    result = subprocess.run([node, "-"], input=harness + note + apply_kind + checks,
                            text=True, capture_output=True, check=False, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_partial_magnet_refresh_retains_only_missing_unavailable_source_rows():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; partial Find retention unverified")
    start = JS.index("  function catalogueId(result){")
    source = JS[start:JS.index("  function coverageNote(response){", start)]
    harness = r"""
const assert=require("node:assert/strict");
const magnetResultLimit=8; // small cap so the shared-cap case stays tiny (page value: 50)
function fixture(){
  const rows=new Map(),groups={film:[],music:[]};
  function add(id,source,kind="film"){
    const entry={kind,provider:catalogueId({source}),freshMeta:id+" · 10 seeds",
      meta:{textContent:id+" · 10 seeds"},row:{removed:false,remove(){this.removed=true}}};
    rows.set(id,entry);return entry;
  }
  return {rows,groups,add};
}
"""
    checks = r"""
{
  const {rows,groups,add}=fixture();
  const fresh=add("fresh","Internet Archive"),stale=add("stale","WebTorrent · Blender Foundation");
  const absent=add("absent","Internet Archive"),unknown=add("unknown","Other");
  const seen=new Set(["fresh"]);groups.film.push(fresh.row);
  assert.equal(retainUnavailableRows(rows,seen,groups,{unavailable_sources:["webtorrent","unknown"]}),1);
  assert.deepEqual(groups.film,[fresh.row,stale.row]);
  assert.equal(rows.get("stale"),stale);
  assert.equal(stale.row.removed,false);assert.equal(absent.row.removed,true);assert.equal(unknown.row.removed,true);
  assert.equal(stale.meta.textContent,"stale · 10 seeds · Previous result; seed count not refreshed");
  const previous=stale.meta.textContent;
  groups.film=[fresh.row];
  assert.equal(retainUnavailableRows(rows,new Set(["fresh"]),groups,{unavailable_sources:["webtorrent"]}),1);
  assert.equal(stale.meta.textContent,previous);
  assert.equal(retainUnavailableRows(rows,new Set(["fresh"]),{film:[fresh.row],music:[]},{}),0);
  assert.equal(stale.row.removed,true);assert.equal(rows.has("stale"),false);
}
{
  const {rows,groups,add}=fixture(),seen=new Set();
  for(let n=0;n<7;n++){const id="new"+n;groups.film.push(add(id,"Internet Archive").row);seen.add(id)}
  const first=add("old1","WebTorrent · Blender Foundation","music"),second=add("old2","WebTorrent · Blender Foundation");
  assert.equal(retainUnavailableRows(rows,seen,groups,{unavailable_sources:["webtorrent"]}),1);
  assert.equal(seen.size,8);assert.equal(rows.size,8);assert.deepEqual(groups.music,[first.row]);assert.equal(second.row.removed,true);
}
{
  const {rows,groups,add}=fixture();
  const fresh=add("same","WebTorrent · Blender Foundation");
  groups.film.push(fresh.row);
  assert.equal(retainUnavailableRows(rows,new Set(["same"]),groups,{unavailable_sources:["webtorrent"]}),0);
  assert.equal(groups.film.length,1);assert.equal(fresh.meta.textContent,fresh.freshMeta);
}
console.log("ok");
"""
    result = subprocess.run([node, "-"], input=harness + source + checks,
                            text=True, capture_output=True, check=False, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.parametrize("requested,expected", [(1, 1), (100, 100), (10000, 100),
                                                 (0, 1), (-1, 1), (None, 50)])
def test_find_maximum_origin_fanout_bounds_peer_validation(monkeypatch, requested, expected):
    import federated_search as fs
    import library_replication as lr
    import replica_store as rs
    from types import SimpleNamespace

    # All supported replica origins return oversized data. Count actual
    # validation work rather than relying on a machine-dependent timer.
    origins = {f"peer-{i:02d}": {"name": str(i), "state": "stale"}
               for i in range(rs.MAX_ORIGINS)}
    calls, validated = [], []
    original = lr.validate_entry

    def validate(entry):
        validated.append(entry)
        return original(entry)

    def row(key):
        return {"content_key": key, "kind": "video", "title": key,
                "sort_title": key, "origin_id": "untrusted"}

    def fetch(origin, path, params):
        assert path == "/mesh/library/search"
        calls.append((origin, params["limit"]))
        return 200, {"entries": [row("shared")] +
                     [row(f"{origin}-{i:04d}") for i in range(499)]}

    monkeypatch.setattr(lr, "validate_entry", validate)
    svc = SimpleNamespace(fetch=fetch)
    rows = [entry for origin in origins for entry in
            fs.FederatedSearch._ask(svc, origin, "x" * 200, requested)]
    assert calls == [(origin, expected) for origin in origins]
    assert len(validated) == len(rows) == rs.MAX_ORIGINS * expected
    merged = fs.merge([row("shared")], rows, origins)
    assert len(merged) == 1 + rs.MAX_ORIGINS * (expected - 1)
    assert merged[0]["content_key"] == "shared"
    assert [copy["origin"] for copy in merged[0]["copies"]] == [
        "local", *sorted(origins)]
    assert all(copy["online"] for copy in merged[0]["copies"])
    # Page the immutable merged snapshot at the full supported page size.
    cursor, seen = None, []
    for _ in range((len(merged) + 99) // 100):
        page = fs.FederatedSearch._page(svc, merged, 10000, cursor, [], False, "x" * 200)
        assert page["partial"] is False
        items = [item for group in page["groups"] for item in group["items"]]
        assert 1 <= len(items) <= 100
        seen.extend(item["id"] for item in items)
        cursor = page["next"]
    assert cursor is None
    assert seen == [entry["content_key"] for entry in merged]
    assert len(seen) == len(set(seen))


def test_mesh_search_saturation_does_not_accumulate_expired_work(monkeypatch):
    import threading
    import federated_search as fs
    import replica_store as rs
    import task_runtime

    width = task_runtime.LIMITS["mesh_search"]
    runtime = task_runtime.Runtime(limits={"mesh_search": width})
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    origins = {f"p{i:02d}": {"name": str(i), "state": "stale"}
               for i in range(rs.MAX_ORIGINS)}
    release = threading.Event()
    entered = [threading.Event() for _ in range(width)]
    fetched = []
    local = {"content_key": "shared", "kind": "video", "title": "Film",
             "sort_title": "film"}

    def occupy(_scope, event):
        event.set()
        assert release.wait(10), "fixture failed to release worker"

    def fetch(origin, _path, _params):
        fetched.append(origin)
        return 200, {"entries": [local]}

    service = fs.FederatedSearch(lambda *_: [local], lambda *_: [],
                                 lambda: origins, fetch, deadline=1)
    try:
        for event in entered:
            runtime.submit("mesh_search", runtime.scope(), lambda scope, e=event: occupy(scope, e))
        assert all(event.wait(2) for event in entered)
        scope, queued = service._submit(list(origins), "film", 100, 5)
        assert len(queued) == rs.MAX_ORIGINS
        service._finish(scope, queued)
        assert scope.cancelled
        assert all(not future.done() for future in queued)
        # Align sixteen independent callers while the worker pool is held.
        # Each makes a snapshot and stream request, without adding any work.
        from concurrent.futures import ThreadPoolExecutor
        callers = threading.Barrier(16, timeout=5)

        def client(_):
            callers.wait()
            page = service.search("film", 100)
            assert page["partial"] and page["pending_origins"] == list(origins)
            assert page["groups"][0]["items"][0]["id"] == "shared"
            frames = list(service.stream("film", 100))
            assert [kind for kind, _ in frames] == ["results", "done"]
            assert frames[-1][1]["partial"]
            assert frames[-1][1]["unavailable_origins"] == list(origins)

        with ThreadPoolExecutor(max_workers=16) as clients:
            list(clients.map(client, range(16)))
        with runtime._lock:
            assert len(runtime._futures) == width + rs.MAX_ORIGINS
        assert not fetched and not service._active

        # Completion callbacks release admission only after queued work has
        # actually drained. No expired query may perform peer I/O.
        settled = [threading.Event() for _ in queued]
        for future, event in zip(queued, settled):
            future.add_done_callback(lambda _, e=event: e.set())
        release.set()
        assert all(event.wait(2) for event in settled)
        assert not fetched
        recovered = service.search("film", 100)
        assert not recovered["partial"] and not recovered["pending_origins"]
        assert sorted(fetched) == sorted(origins)
        item = recovered["groups"][0]["items"][0]
        assert [copy["origin"] for copy in item["copies"]] == ["local", *sorted(origins)]
        assert not service._active
    finally:
        release.set()
        service.close()
        assert runtime.shutdown(budget=5)


def test_mesh_search_distinguishes_empty_peer_reply_from_unavailable_peer(monkeypatch):
    import federated_search as fs
    import task_runtime

    runtime = task_runtime.Runtime(limits={"mesh_search": 2})
    monkeypatch.setattr(task_runtime, "shared", lambda: runtime)
    origins = {name: {"state": "stale"} for name in ("empty", "failed")}

    def fetch(origin, _path, _params):
        return (200, {"entries": []}) if origin == "empty" else (503, {})

    service = fs.FederatedSearch(lambda *_: [], lambda *_: [], lambda: origins,
                                 fetch, deadline=1)
    try:
        page = service.search("film")
        assert page["partial"] and page["pending_origins"] == ["failed"]
        events = list(service.stream("film"))
        assert events[-1] == ("done", {"q": "film", "partial": True,
                                      "unavailable_origins": ["failed"]})
    finally:
        service.close()
        assert runtime.shutdown(budget=5)


def test_mesh_search_terminal_feedback_distinguishes_incomplete_from_empty():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js unavailable; Find terminal feedback unverified")
    start = JS.index("  function renderMeshStatus(d,n,settled=false){")
    source = JS[start:JS.index("  function stop(){searchGeneration++", start)]
    harness = r"""
const assert=require("node:assert/strict");
const status={textContent:""},input={value:"film"};
let availableOnly=false;
"""
    checks = r"""
renderMeshStatus({pending_origins:["a","b"]},2);
assert.match(status.textContent,/still checking 2 computers/);
renderMeshStatus({partial:true,unavailable_origins:["a"]},2,true);
assert.equal(status.textContent,"2 results. Incomplete search: 1 computer could not be checked. Try again.");
renderMeshStatus({partial:true,unavailable_origins:["a","b"]},0,true);
assert.match(status.textContent,/No matches from checked libraries. Incomplete search: 2 computers/);
renderMeshStatus({partial:false,unavailable_origins:[]},0,true);
assert.match(status.textContent,/No shared library matches/);
assert.doesNotMatch(status.textContent,/Incomplete|checking/);
console.log("ok");
"""
    result = subprocess.run([node, "-"], input=harness+source+checks,
                            text=True, capture_output=True, check=False, timeout=15)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


@pytest.mark.parametrize("held_lane", ["mesh_search", "network"])
def test_full_mesh_search_roster_and_cast_network_lane_are_independent(monkeypatch, held_lane):
    """Real worker pools, blocked fake peer I/O, no receiver or network traffic."""
    import threading
    import federated_search as fs
    import replica_store as rs
    import task_runtime as tr

    # Explicit lanes let the historical wrong-lane routing fail the same oracle.
    width = tr.LIMITS["network"]
    runtime = tr.Runtime(limits={"network": width, "mesh_search": width})
    monkeypatch.setattr(tr, "shared", lambda: runtime)
    origins = {f"p{i:02d}": {"state": "stale"} for i in range(rs.MAX_ORIGINS)}
    entered = [threading.Event() for _ in range(width)]
    release = threading.Event()
    probe = threading.Event()
    fetched = []
    lock = threading.Lock()
    row = {"content_key": "shared", "kind": "video", "title": "Film"}

    def hold(index):
        entered[index].set()
        assert release.wait(10), "fixture did not release held lane"

    def fetch(origin, _path, _params):
        with lock:
            index = len(fetched)
            fetched.append(origin)
        if held_lane == "mesh_search" and index < width:
            hold(index)
        return 200, {"entries": [row]}

    service = fs.FederatedSearch(lambda *_: [row], lambda *_: [],
                                 lambda: origins, fetch, deadline=3)
    try:
        if held_lane == "network":
            for index in range(width):
                runtime.submit("network", runtime.scope(), lambda _, i=index: hold(i))
            assert all(event.wait(2) for event in entered)
            page = service.search("film", 100)
            assert page["partial"] is False, "network traffic starved discovery"
            assert sorted(fetched) == sorted(origins)
            assert len(page["groups"][0]["items"][0]["copies"]) == rs.MAX_ORIGINS + 1
        else:
            scope, queued = service._submit(list(origins), "film", 100, 5)
            assert len(queued) == rs.MAX_ORIGINS
            assert all(event.wait(2) for event in entered)
            # The progressive-upload cast dispatcher uses this ordinary lane.
            work = runtime.submit("network", runtime.scope(), lambda _: probe.set())
            assert probe.wait(2), "live search starved the cast network lane"
            assert work.result(2) is None
            assert not release.is_set()
            assert len(fetched) == width
            service._finish(scope, queued)
            release.set()
            for future in queued:
                future.result(2)
            assert len(fetched) == width, "cancelled queued peers performed I/O"
        assert tr.LIMITS["mesh_search"] == width
    finally:
        release.set()
        service.close()
        assert runtime.shutdown(budget=5)


def test_accepted_queue_layout_uses_action_identity_not_primary_paint():
    from portal_page_queue_finish_css import CSS
    assert CSS.count(".queue-actions>[data-queue-action]") >= 2
    assert ".queue-actions>[data-entry-action]" not in CSS
    assert 'button[data-queue-action="remove"]:not(:disabled)' in CSS
    assert "background:var(--card);color:var(--danger);border:1px solid var(--danger)" in CSS


def test_remove_paused_external_playback_is_view_only_and_session_scoped():
    assert _run_client(r"""
const paused={active:true,external_view:true,external_app:"Spotify",state:"PAUSED",
  session_id:"one",title:"Episode",receiver:"TV"};
const poll=state=>{renderRoomTransfers(state);paintIncoming()};
const button=()=>queue.children[0].children[1].children[2];
poll(paused);
assert.equal(button().hidden,false);
assert.equal(button().textContent,"Remove");
els.openUploadEntry=new El("button");
els.openUploadEntry.focus=options=>{
  assert.deepEqual(options,{preventScroll:true});
  document.activeElement=els.openUploadEntry;
};
document.activeElement=button();
button().click();
assert.equal(document.activeElement,els.openUploadEntry);
assert.equal(els.queueFeedback.textContent,"Paused external playback hidden from this Queue.");
poll({...paused,position:20});
assert.equal(queue.children.length,0);
poll({...paused,state:"PLAYING"});
assert.equal(button().hidden,true);
poll(paused);button().click();
poll({...paused,session_id:"two"});
assert.equal(button().hidden,false);
button().click();
poll({...paused,session_id:"two",title:"Next episode"});
assert.equal(button().hidden,false);
poll({...paused,external_view:false});
assert.equal(button().hidden,true);
assert.deepEqual(posts,[]);
console.log(JSON.stringify(queue.children[0].getAttribute("aria-current")));
""", []) == "true"
