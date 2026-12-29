"""Room handoff, spectator privacy and game formats without physical receivers."""
import json
import shutil
import subprocess
import unittest

import portal_screens
import superquiz_page_script_c as phone
import superquiz_questions as quiz
import superquiz_rooms

CARD = {"question": "What is the capital of France?", "answer": "Paris",
        "incorrect_answers": ["London", "Rome", "Dublin"], "category": "Geography"}


class PartyTargetTests(unittest.TestCase):
    def test_room_styles_on_the_public_board(self):
        for style in quiz.PARTY_EXTRAS:
            batch = quiz._room_question_batch([CARD], [style])
            q = batch[0]
            self.assertEqual(q["style"], style)
            if style == "duel":
                self.assertEqual(len(q["options"]), 2)
                self.assertIn("Paris", q["options"])
            else:
                self.assertEqual(q["type"], "short_answer")
                self.assertNotIn("paris", q["question"].casefold())
                if style == "anagram":
                    letters = q["question"].split()[1]
                    self.assertEqual(sorted(letters), sorted("PARIS"))
                else:
                    self.assertIn("P_R_S", q["question"])
            store = superquiz_rooms.RoomStore()
            made = store.create(batch, "Uma")
            code, token = made["code"], made["host_token"]
            guest = store.join(code, "Arthur")["player_id"]
            store.start(code, token)
            store.answer(code, guest, "Prais", question_index=0)
            store.answer(code, made["host_player_id"], "Paris", question_index=0)
            view = store.board(code)
            self.assertEqual(view["answered_count"], 2)
            self.assertNotIn("answer", view["question"])
            self.assertNotIn(token, json.dumps(view))
            self.assertNotIn(guest, json.dumps(view))
            self.assertTrue(all(p["id"] is None for p in view["players"]))
            store.reveal(code, token)
            self.assertEqual({p["name"]: p["correct"] for p in store.board(code)["players"]},
                             {"Uma": True, "Arthur": False})

    def test_mixed_formats_and_symbol_fallback(self):
        formats = list(quiz.ROOM_FORMATS + quiz.PARTY_EXTRAS)
        batch = quiz._room_question_batch([CARD] * 6, formats)
        self.assertEqual({q.get("style", q["type"]) for q in batch}, set(formats))
        for value in ("2", "水", "New York", "AAAA"):
            card = quiz._room_question_batch([dict(CARD, answer=value)], ["anagram"])[0]
            self.assertEqual(card["style"], "duel")
            self.assertIn(value, card["options"])

    def test_board_retry_and_busy_screen(self):
        registry = portal_screens.ScreenRegistry(can_transcode=lambda: True)
        sid = registry.register("owner-key", "owner", "TV", {"video/mp4"}).id
        for _ in range(2):
            registry.command(sid, "board", value="AB12CD", command_id="1234-55")
        self.assertEqual([o["url"] for o in registry.poll(sid, "owner-key", 0)["orders"]],
                         ["/superquiz/tv?room=AB12CD&from=screen"])
        registry.command(sid, "play", item="film", suffix=".mp4")
        with self.assertRaises(portal_screens.ScreenError):
            registry.command(sid, "board", value="AB12CD")

    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_discovery_and_handoff(self):
        controls = phone.PART[phone.PART.index("  const roomFetch ="):phone.PART.index("  const myLine =")]
        script = r"""
const assert = require("node:assert/strict"), crypto = require("node:crypto").webcrypto;
const window={}, document={}, location={origin:"http://localhost:9000",hostname:"localhost"};
const snap={lan_enabled:true,lan_address_available:true,join_url:"http://192.168.1.2:9000/superquiz/?room=AB12CD"};
const seat={code:"AB12CD",hostToken:"never-share"}, stopped=false, nodes=[], posts=[];
let tick, calls=0, screens=[], cleared=false;
const sheet=()=>{}, qrSvg=link=>{assert.equal(link,"http://192.168.1.2:9000/superquiz/tv?room=AB12CD")};
const setInterval=fn=>{tick=fn;return 1},clearInterval=()=>{cleared=true};
const h=(tag,props)=>{let node={...props,isConnected:true,replaceChildren(){}}; nodes.push(node);return node};
const fetch=async (path,opts)=>{
  calls++;
  if(opts.method==="POST") {
    posts.push({path,opts});
    if(posts.length===1) throw new Error("Receipt lost");
  }
  return {ok:true,json:async()=>({screens,csrf:"test"})};
};
const flush=()=>new Promise(resolve=>setImmediate(resolve));
""" + controls + r"""
(async()=>{
 tvSheet();await flush();
 screens=[{id:"abc12345",name:"TV",ready:true,state:"idle"},
          {id:"def12345",name:"Radio",ready:true,state:"playing",item:"song"},
          {id:"12345678",name:"Den",ready:false}];
 tick();await flush();
 assert(nodes.some(n=>n.text==="In use" && n.disabled));
 assert(nodes.some(n=>n.text==="Offline" && n.disabled));
 const target=nodes.find(n=>n.text==="Cast the quiz here");
 await Promise.all([1,2].map(()=>target.onclick({currentTarget:target})));
 assert.equal(posts.length,1);
 assert.equal(posts[0].path,"/api/screens/abc12345/command");
 assert.equal(posts[0].opts.headers["X-CSRF-Token"],"test");
 assert.equal(JSON.parse(posts[0].opts.body).value,seat.code);
 assert(!JSON.stringify(posts).includes(seat.hostToken));
 assert.equal(target.textContent,"Try again");
 await target.onclick({currentTarget:target});
 assert.equal(posts.length,2);
 assert.equal(posts[0].opts.body, posts[1].opts.body);
 assert.equal(target.textContent,"Sent");
 nodes.forEach(n=>n.isConnected=false);const before=calls;tick();await flush();
 console.log(JSON.stringify({cleared, callsAfterClosing: calls-before, label: target.textContent,
   unavailable: nodes.filter(n=>n.disabled===true).map(n=>n["aria-label"]),
   posts: posts.map(p=>({path:p.path, csrf:p.opts.headers["X-CSRF-Token"], body:JSON.parse(p.opts.body)}))}));
})().catch(e=>{console.error(e); process.exitCode=1});
"""
        done = subprocess.run(["node", "-e", script], check=True, timeout=10, capture_output=True, encoding="utf-8")
        seen = json.loads(done.stdout)
        self.assertEqual((seen["cleared"], seen["callsAfterClosing"], seen["label"]), (True, 0, "Sent"))
        # The screen just sent to stays locked too, so a second tap cannot resend.
        self.assertEqual(seen["unavailable"], ["TV · Cast the quiz here", "Radio · In use", "Den · Offline"])
        self.assertNotIn("never-share", done.stdout)
        first, retry = seen["posts"]
        self.assertEqual(first, retry)   # the retry repeats one command, so a TV cannot be told twice
        self.assertEqual((first["path"], first["csrf"]), ("/api/screens/abc12345/command", "test"))
        self.assertTrue(first["body"].pop("command_id"))
        self.assertEqual(first["body"], {"action": "board", "value": "AB12CD"})
