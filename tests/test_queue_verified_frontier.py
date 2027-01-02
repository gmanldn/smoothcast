"""#8188: the shared queue row says how much of a torrent is verified, and says so when it is unknown."""
from __future__ import annotations

import pytest

from test_ring1_queue_actions import OWNER, SOURCES, _run_client, _seed, room  # noqa: F401 - room is a fixture

FACTS = r"""
const output=[];
for(const fixture of CASES){
  renderLinkJobs({link_jobs:[]});paintIncoming();
  renderLinkJobs({link_jobs:[fixture]});paintIncoming();
  const cells=queue.children[0].children[3].children[0].children;
  output.push(Object.fromEntries(cells.map(cell=>[cell.children[0].textContent,cell.children[1].textContent])));
}
console.log(JSON.stringify(output));
"""


def _facts(jobs, url=SOURCES[1], stage="downloading", **fields):
    job = _seed(jobs, url, stage, OWNER)
    for name, value in fields.items():
        setattr(job, name, value)
    return _run_client(FACTS, [jobs.snapshot(OWNER)[0]])[0]


def test_a_magnet_row_shows_its_verified_prefix_tail_and_catalogue_facts(room):  # noqa: F811
    facts = _facts(room[0], received=900, total=5000, playable=700, tail_ready=True,
                   catalogue_size=4800, search_seeds=12, search_seeds_at=1.0)
    assert facts["Verified prefix"] == "700B", "the verified part, not the 900 bytes received"
    assert facts["Verified tail window"] == "Present"
    assert facts["Catalogue size"] == "4800B"
    assert facts["Seeds at search"] == "12 (tracker observation; not live)"
    assert facts["Early playback"] == "Not available yet"


def test_a_magnet_row_admits_what_it_does_not_know(room):  # noqa: F811
    facts = _facts(room[0], received=900, total=5000)
    assert facts["Verified prefix"] == "Not reported"
    assert facts["Verified tail window"] == "Not established"
    assert facts["Catalogue size"] == facts["Seeds at search"] == facts["Container duration"] == "Unknown"


@pytest.mark.parametrize("stage", ["resolving", "verifying", "failed"])
def test_an_old_frontier_is_not_shown_once_the_download_is_not_running(room, stage):  # noqa: F811
    facts = _facts(room[0], stage=stage, received=900, total=5000, playable=700, tail_ready=True)
    assert facts["Verified prefix"] == "Not reported"
    assert facts["Verified tail window"] == "Not established"


def test_a_youtube_row_makes_no_torrent_claims(room):  # noqa: F811
    facts = _facts(room[0], url=SOURCES[0], received=900, total=5000, playable=700, tail_ready=True)
    assert not {"Verified prefix", "Verified tail window", "Seeds at search", "Early playback"} & set(facts)


DETAIL = r"""
const output=[];
for(const fixture of CASES){
  renderLinkJobs({link_jobs:[]});paintIncoming();
  renderLinkJobs({link_jobs:[fixture]});paintIncoming();
  const cells=queue.children[0].children[3].children[0].children;
  const facts=Object.fromEntries(cells.map(cell=>[cell.children[0].textContent,cell.children[1].textContent]));
  output.push([queue.children[0].children[0].children[1].textContent,facts["Live peers"]]);
}
console.log(JSON.stringify(output));
"""


@pytest.mark.parametrize("stage,counts,shown,fact", [
    ("downloading", (25, 18), "18 seeds connected", "18 seeds connected; 25 connections open or being tried"),
    ("downloading", (4, 1), "1 seed connected", "1 seed connected; 4 connections open or being tried"),
    # aria2 counts an address it is still calling as a connection, so this must not say "connected".
    ("resolving", (5, 0), "Trying 5 peers", "No seed connected; 5 connections open or being tried"),
    ("resolving", (1, 0), "Trying 1 peer", "No seed connected; 1 connection open or being tried"),
    ("downloading", (0, 0), "No peers connected right now. Still looking.", "None"),
])
def test_a_magnet_row_says_who_is_connected_now(room, stage, counts, shown, fact):  # noqa: F811
    job = _seed(room[0], SOURCES[1], stage, OWNER)
    room[0]._peers(job, *counts)
    [[detail, live]] = _run_client(DETAIL, [room[0].snapshot(OWNER)[0]])
    assert detail.split(" \u00b7 ").count(shown) == 1, detail
    assert live == fact


@pytest.mark.parametrize("url,stage", [(SOURCES[1], "verifying"), (SOURCES[1], "failed"), (SOURCES[0], "downloading")])
def test_a_row_without_a_running_torrent_says_nothing_about_peers(room, url, stage):  # noqa: F811
    job = _seed(room[0], url, stage, OWNER)
    room[0]._peers(job, 25, 18)
    [[detail, live]] = _run_client(DETAIL, [room[0].snapshot(OWNER)[0]])
    assert "seed" not in detail and "peer" not in detail
    assert live in (None, "Not reported")


def test_an_uncounted_torrent_is_not_shown_as_having_no_peers(room):  # noqa: F811
    _seed(room[0], SOURCES[1], "downloading", OWNER)
    [[detail, live]] = _run_client(DETAIL, [room[0].snapshot(OWNER)[0]])
    assert "No peers" not in detail and live == "Not reported"
