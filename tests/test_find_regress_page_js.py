"""#8932: the Find page's 401 retry, automatic re-search and stale replies, run in Node."""
from __future__ import annotations

import shutil

import pytest

from test_find_portal import _check_find

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="Node.js required")

# Every case counts requests and stops a runaway page instead of hanging.
PRELUDE = r"""
const sent=[];let replies=[],rejoins=0,rejoin=async()=>{csrf="rejoined";return true};
postMagnetStream=async(body,signal,progress)=>{sent.push(body.q);
  if(sent.length>6)throw Error("runaway search loop");
  const next=replies.length>1?replies.shift():replies[0];return next(body,progress)};
async function rejoinForSearch(){rejoins++;return rejoin()}
const settle=async()=>{for(let i=0;i<40;i++)await new Promise(resolve=>setImmediate(resolve))};
const expired=()=>{throw Object.assign(Error("Session expired"),{status:401})};
const row=(n,title)=>({id:String(n).repeat(40),title,kind:"film",source:"Internet Archive",duration:90});
const reply=(works,results=[])=>()=>({works,results});
const film=(title,match_rank=0,year=1990)=>({kind:"film",title,year,match_rank});
const start=async q=>{input.value=q;search.listeners.click[0]();await settle()};
//SOURCE
(async()=>{
//CASE
})().catch(error=>{console.error(error);process.exitCode=1});
"""


def _check_page(body: str) -> None:
    head, tail = PRELUDE.split("//CASE")
    _check_find(head + body + tail)


def test_a_second_401_for_the_same_search_is_shown_not_retried_forever():
    _check_page(r"""
replies=[expired];await start("open film");
assert.deepEqual(sent,["open film","open film"]);assert.equal(rejoins,1);
assert.match(status.textContent,/Session expired/);
""")


def test_a_refused_rejoin_does_not_resend():
    _check_page(r"""
replies=[expired];rejoin=async()=>false;await start("open film");
assert.deepEqual(sent,["open film"]);assert.match(status.textContent,/Session expired/);
""")


def test_typing_while_rejoining_abandons_the_old_search():
    _check_page(r"""
replies=[expired];
rejoin=async()=>{input.value="something else";input.dispatchEvent({type:"input"});csrf="rejoined";return true};
await start("open film");
assert.deepEqual(sent,["open film"]);
""")


def test_a_successful_search_allows_one_retry_again_later():
    _check_page(r"""
replies=[expired,reply([],[row("a","Open film")]),expired,reply([],[row("a","Open film")])];
await start("open film");await start("open film");
assert.equal(sent.length,4);assert.equal(rejoins,2);
""")


def test_the_automatic_search_stops_after_one_corrected_title():
    _check_page(r"""
replies=[reply([film("Jaws")]),reply([film("Jaws",2)])];await start("jaws spielberg");
assert.deepEqual(sent,["jaws spielberg","Jaws"]);assert.equal(input.value,"Jaws");
""")


@pytest.mark.parametrize("works,results", [
    ('[film("Jaws"),film("Jaws 2")]', "[]"),             # two different films: no guess
    ('[film("Jaws",2)]', "[]"),                          # already the typed title
    ('[film("Jaws",1)]', "[]"),
    ('[{kind:"show",title:"Jaws",match_rank:0}]', "[]"),
    ('[film(7),null,{kind:"film",match_rank:0}]', "[]"),
    ('[film("Jaws")]', '[row("a","Jaws spielberg cut")]'),  # downloads were found
    ('"not a list"', "[]"),
])
def test_no_automatic_search_without_one_clear_film_and_no_downloads(works, results):
    _check_page(rf"""
replies=[reply({works},{results})];await start("jaws spielberg");
assert.deepEqual(sent,["jaws spielberg"]);assert.equal(input.value,"jaws spielberg");
""")


def test_editions_of_one_title_are_searched_once():
    _check_page(r"""
replies=[reply([film("The Godfather",0,1972),film("Godfather",0,1991)]),reply([])];
await start("godfather coppola");
assert.equal(sent.length,2);assert.equal(sent[1],"The Godfather");
""")


def test_a_late_reply_for_an_old_query_neither_renders_nor_researches():
    _check_page(r"""
let release;
replies=[()=>new Promise(resolve=>{release=resolve}),reply([],[row("b","New")])];
await start("jaws spielberg");
input.value="new";input.dispatchEvent({type:"input"});
release({works:[film("Jaws")],results:[row("a","Old")]});await settle();
assert.equal(input.value,"new");assert.ok(!sent.includes("Jaws"));
assert.equal(out.querySelectorAll(".queue-item").length,0);
""")
