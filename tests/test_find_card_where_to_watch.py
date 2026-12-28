"""#9100: an opened film card lists where it can be watched."""
import json
import re
import shutil
import subprocess

import pytest

import portal_page_js

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is required")


def _functions():
    found = re.search(r"  function watchLinks\(.*?(?=\n  async function drain)",
                      portal_page_js.JS, re.S)
    assert found
    return found.group(0)


def _open_card(reply, opens=1):
    script = f"""
const make=()=>({{dataset:{{}},kids:[],isConnected:true,textContent:"",setAttribute(){{}},
  append(x){{this.kids.push(x)}},get childElementCount(){{return this.kids.length}}}});
globalThis.document={{createElement:make}};
const watchOffer={{subscription:"Stream",free:"Free",rent:"Rent",buy:"Buy"}};
const asked=[];
const post=async(path,body)=>{{asked.push(body);const r={json.dumps(reply)};if(r===null)throw Error("x");return r}};
{_functions()}
let toggle; const details=make(); details.addEventListener=(_,fn)=>{{toggle=fn}};
addCardWatch(details,"Elf (2003)");
(async()=>{{const before=asked.length; details.open=true;
for(let i=0;i<{opens};i++)await toggle();
const box=details.kids[0];
console.log(JSON.stringify({{before,asked,text:box.textContent,links:box.kids.map(a=>[a.textContent,a.href])}}))}})();
"""
    done = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_opening_a_film_card_asks_once_and_links_each_https_provider():
    out = _open_card({"providers": [
        {"provider": "ITVX", "offer_type": "free", "link": "https://www.themoviedb.org/movie/10719/watch"},
        {"provider": "Bad", "offer_type": "rent", "link": "javascript:alert(1)"},
    ]}, opens=2)
    assert out["before"] == 0
    assert out["asked"] == [{"q": "Elf (2003)", "kind": "film"}]
    assert out["links"] == [["ITVX · Free", "https://www.themoviedb.org/movie/10719/watch"]]


def test_a_film_with_no_listing_says_so():
    out = _open_card({"providers": []})
    assert out["links"] == [] and out["text"] == "No streaming or rental listing found."


def test_a_failed_lookup_is_asked_again_on_reopen():
    out = _open_card(None, opens=2)
    assert len(out["asked"]) == 2 and out["links"] == []


def test_only_tmdb_matched_films_get_the_links():
    assert 'if(kind==="film"&&work.details_source==="TMDB")addCardWatch' in portal_page_js.JS
