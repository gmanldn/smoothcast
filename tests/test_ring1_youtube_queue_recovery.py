"""Fast offline regressions for verified link placement and official-player handoff."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import link_acquisition as links
import portal
from test_portal_queue import _next_host, _uploaded
from test_ring1_queue_actions import _run_client, _seed, room as _room

# Register the shared fixture under its original pytest name without import shadowing.
room = _room

YOUTUBE = "https://www.youtube.com/watch?v=abcdefghijk"
MAGNET = "magnet:?xt=urn:btih:" + "a" * 40


@pytest.mark.parametrize("playing", ["/private/one.mkv", "/private/unlisted.mkv"])
def test_verified_link_joins_next_at_live_revision(tmp_path, playing):
    host = _next_host(tmp_path)
    host.now_playing = playing
    path = _uploaded(tmp_path / "uploads", "youtube")
    payload = {"path": str(path), "_portal_source": "link"}
    assert host._portal_queue_action("queue_add", payload) == "Queued next."
    resolved = str(path.resolve())
    expected = (["/private/one.mkv", resolved, "/private/two.mkv"]
                if playing == "/private/one.mkv"
                else [resolved, "/private/one.mkv", "/private/two.mkv"])
    assert host.queue == expected
    assert host.now_playing == playing
    host._portal_queue_action("queue_add", payload)
    assert host.queue == expected


@pytest.mark.parametrize("url,stage,actor,allowed", [
    (YOUTUBE, "failed", "guest", True),
    (YOUTUBE, "failed", "revoked", False),
    (YOUTUBE, "pending", "guest", False),
    (YOUTUBE, "ready", "guest", False),
    (MAGNET, "failed", "guest", False),
])
def test_explicit_watch_authority_and_snapshot_privacy(room, url, stage, actor, allowed):
    jobs, scheduled, delivered = room
    job = _seed(jobs, url, stage, "owner")
    row = jobs.snapshot(actor)[0]
    assert row["can_watch"] is allowed
    assert job.source.identity not in json.dumps(row)
    if allowed:
        assert jobs.watch_url(actor, job.id) == YOUTUBE
    else:
        with pytest.raises(links.LinkError):
            jobs.watch_url(actor, job.id)
    assert not scheduled and not delivered


def test_superseded_failed_link_has_no_watch_route(room):
    jobs, _, _ = room
    job = _seed(jobs, YOUTUBE, "failed", "owner")
    new = links._Job("b" * 24, "guest", "new", job.source, stage="pending")
    jobs._jobs[new.id] = new
    assert not jobs.snapshot("guest")[0]["can_watch"]
    with pytest.raises(links.LinkError) as denied:
        jobs.watch_url("guest", job.id)
    assert denied.value.status == 404


def test_watch_http_redirect_is_only_to_canonical_youtube(room):
    jobs, _, _ = room
    job = _seed(jobs, YOUTUBE, "failed", "owner")
    responses = []
    handler = SimpleNamespace(
        path="/api/link-jobs/watch?id=" + job.id,
        server=SimpleNamespace(link_jobs=jobs, _session_key=lambda _: "guest"),
        _cookie_token=lambda: "cookie",
        _authorized=lambda path, method: (path, method) == ("/api/link-jobs/watch", "GET"),
        _throttle=lambda _: False,
        _send=lambda status, payload, **kw: responses.append((status, payload, kw)),
        _error=lambda status, message: responses.append((status, message)),
    )
    portal._Handler._watch_link(handler, "/api/link-jobs/watch")
    assert responses == [(303, b"", {"extra_headers": {"Location": YOUTUBE}})]
    handler.path += "&id=" + job.id
    portal._Handler._watch_link(handler, "/api/link-jobs/watch")
    assert responses[-1][0] == 400


def test_browser_keeps_playable_queue_above_failed_youtube_and_offers_watch(room):
    jobs, _, _ = room
    _seed(jobs, YOUTUBE, "failed", "owner")
    row = jobs.snapshot("guest")[0]
    result = _run_client(r"""
const committed=new El("li");committed.dataset.queueId="ready";
queue.append(committed);
queueLinkJobs=CASES;
paintIncoming();paintIncoming();
const pending=queue.children[1],watch=pending.children[1].children[3];
console.log(JSON.stringify({order:queue.children[0]===committed,
  count:queue.children.length,visible:!watch.hidden,text:watch.textContent,
  href:watch.href,target:watch.target,rel:watch.rel}));
""", [row])
    assert result == {"order": True, "count": 2, "visible": True, "text": "Open in YouTube",
                      "href": "/api/link-jobs/watch?id=" + row["id"],
                      "target": "_blank", "rel": "noopener noreferrer"}
