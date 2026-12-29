"""SuperQuiz page: script, slice 3 of 3 (#9458). Joined by ``superquiz_page``; split only to keep modules small.

The QR encoder is carried over from the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later).
"""
from __future__ import annotations

PART = r"""}

let castLobby = "";
function hostSheet(intent) {
  const casting = intent === "cast";  // normal setup receives a click event
  const saved = Object.assign({count: 10, clock: 20, read: 5, listed: true, handsFree: true, finale: true, styles: ["multiple_choice"]}, store.get("partySetup", {}));
  const picker = topicPicker(saved);
  const styles = h("div", {class: "chips", role: "group", "aria-label": "Answer styles"}, STYLES.map(([value, text]) =>
    h("button", {class: "chip", type: "button", "aria-pressed": String(saved.styles.includes(value)), text, onclick: (event) => {
      const on = !saved.styles.includes(value);
      if (!on && saved.styles.length === 1) { toast("Keep at least one answer style."); return; }
      saved.styles = on ? saved.styles.concat(value) : saved.styles.filter((s) => s !== value);
      event.currentTarget.setAttribute("aria-pressed", String(on)); sfx.tap();
    }})));
  const go = h("button", {class: "btn primary wide", type: "button", text: casting ? "Open room & choose TV" : "Open the room", onclick: async () => {
    store.set("partySetup", saved); go.disabled = true; go.textContent = "Opening…";
    try {
      const room = await api("POST", "/rooms", {count: saved.count, host_name: profile.name, categories: saved.topics, reveal_seconds: saved.read,
        listed: saved.listed, formats: saved.styles, timer_seconds: saved.clock, auto_advance: saved.handsFree !== false, finale: saved.finale !== false});
      castLobby = casting ? room.code : "";
      closeSheet(); enterRoom({code: room.code, playerId: room.host_player_id, hostToken: room.host_token});
    } catch (error) { toast(error.message); go.disabled = false; go.textContent = "Try again"; }
  }});
  sheet(casting ? "Cast to TV" : "Host a room",
    casting ? h("p", {class: "muted small", text: "Choose your round, then pick a display. Everyone joins from a phone on the same Wi-Fi. You play too."}) : null,
    picker,
    chipGroup("Questions", PARTY_LENGTHS, saved.count, (value) => { saved.count = Number(value); }),
    chipGroup("Clock per question", PARTY_CLOCKS, saved.clock, (value) => { saved.clock = Number(value); }),
    h("div", {class: "field"}, h("span", {text: "Answer styles"}), styles),
    chipGroup("Time to read the answer", READ_TIMES.map(([v, t]) => [v, t + " · " + v + "s"]), saved.read, (value) => { saved.read = Number(value); }),
    toggle("Hands-free hosting", "Reveals when everyone has answered and moves on by itself. You can still tap Reveal or Next.", saved.handsFree !== false, (on) => { saved.handsFree = on; }),
    toggle("Double-points finale", "The last question of a game of three or more counts double", saved.finale !== false, (on) => { saved.finale = on; }),
    toggle("Show in the room list", "People on this Wi-Fi can find it without the code", saved.listed, (on) => { saved.listed = on; }),
    go);
}

async function joinRoom(code) {
  if (!profile.name) { askName(() => joinRoom(code)); return; }
  try {
    const seat = await api("POST", "/rooms/" + encodeURIComponent(code) + "/join", {name: profile.name});
    presence.dismissed.push(code); presence.invites = presence.invites.filter((i) => i.code !== code);
    sfx.join(); enterRoom({code, playerId: seat.player_id, hostToken: ""});
  } catch (error) {
    if (/already in this room/i.test(error.message)) {
      const input = h("input", {class: "input", maxlength: "32", value: profile.name + " 2", "aria-label": "Name for this room"});
      const retry = async () => {
        try { const seat = await api("POST", "/rooms/" + encodeURIComponent(code) + "/join", {name: cleanName(input.value)}); closeSheet(); enterRoom({code, playerId: seat.player_id, hostToken: ""}); }
        catch (again) { toast(again.message); }
      };
      sheet("Someone here is already " + profile.name, h("p", {class: "muted", text: "Pick a different name for this room."}), input,
        h("button", {class: "btn primary wide", type: "button", text: "Join", onclick: retry}));
    } else { toast(error.message); if (error.status === 404) partyStart(code); }
  }
}

function enterRoom(seat) {
  party = seat; store.set("party", seat); window.sqBusy = true;
  // Once joined, refreshing after an explicit leave must not rejoin the QR room.
  const url = new URL(location.href);
  if (url.searchParams.has("room")) {
    url.searchParams.delete("room");
    history.replaceState(history.state, "", url.href);
  }
  const path = "/rooms/" + encodeURIComponent(seat.code);
  const headers = {"X-SuperQuiz-Player": seat.playerId || "", "X-SuperQuiz-Host": seat.hostToken || ""};
  const post = (action, body) => api("POST", path + "/" + action, Object.assign({host_token: seat.hostToken, player_id: seat.playerId}, body || {}), headers);
  let snap = null, screenKey = "", timer = 0, busy = false, deadline = 0, lastTick = 0, celebrated = -1, paint = () => {}, offline = false, stopped = false;
  const me = () => (snap ? snap.players.find((p) => p.id === seat.playerId) : null);
  const leaveLocal = () => { stopped = true; clearInterval(timer); party = null; store.drop("party"); window.sqBusy = false; window.sqLeave = null; };
  window.sqLeave = leaveLocal;
  const act = async (action, body, quiet) => {
    if (busy) return null; busy = true;
    try { const reply = await post(action, body); return reply; }
    catch (error) { if (!quiet) toast(error.message); return null; }
    finally { busy = false; poll(); }
  };

  const ended = (title, text) => {
    leaveLocal();
    show(h("section", {class: "card stack result"}, h("span", {class: "eyebrow", text: "Party mode"}), h("h2", {text: title}), h("p", {class: "muted", text}),
      h("button", {class: "btn primary wide", type: "button", text: "Home", onclick: home})));
  };

  // ---- reactions, and putting the game on a TV ----
  const REACTIONS = ["👏", "😂", "🔥", "😮", "😭", "🎉", "🤔", "💪"];
  const reactBar = () => (seat.playerId ? h("div", {class: "reacts", role: "group", "aria-label": "Send a reaction to the TV"},
    REACTIONS.map((emoji) => h("button", {class: "react", type: "button", "aria-label": "React " + emoji, text: emoji, onclick: (event) => {
      const button = event.currentTarget; button.classList.remove("sent"); void button.offsetWidth; button.classList.add("sent");
      post("react", {emoji}).catch(() => {}); }}))) : null);
  const roomFetch = async (method, target, body, csrf) => {
    const options = {method, cache: "no-store", credentials: "same-origin", headers: {}};
    if (body !== undefined) { options.headers["Content-Type"] = "application/json"; options.body = JSON.stringify(body); }
    if (csrf) options.headers["X-CSRF-Token"] = csrf;
    const response = await fetch(target, options);
    let data = null; try { data = await response.json(); } catch (_) { data = null; }
    if (!response.ok) { const error = new Error((data && data.error) || "SmoothCast could not do that."); error.status = response.status; throw error; }
    return data || {};
  };
  const tvSheet = () => {
    const link = snap && snap.join_url ? new URL("tv?room=" + encodeURIComponent(seat.code), snap.join_url).href
      : location.origin + "/superquiz/tv?room=" + encodeURIComponent(seat.code);
    const status = h("p", {class: "muted small", text: "Looking for SmoothCast screens…"}), list = h("div", {class: "stack"});
    const cast = async (screen, button) => {
      button.disabled = true;
      try {
        const session = await roomFetch("GET", "/api/session");
        await roomFetch("POST", "/api/screens/" + encodeURIComponent(screen.id) + "/command", {action: "board", value: seat.code}, session.csrf);
        button.textContent = "On that screen"; toast("The quiz is on " + screen.name + ".");
      } catch (error) { button.disabled = false; toast(error.message); }
    };
    const load = async () => {
      try {
        const screens = ((await roomFetch("GET", "/api/screens")).screens || []);
        status.textContent = screens.length ? "Pick a screen. It switches to the quiz straight away."
          : "No SmoothCast screen is open yet. On the TV, open SmoothCast's address followed by /screen, then come back here.";
        list.replaceChildren(...screens.map((screen) => h("div", {class: "item"}, h("span", {class: "grow", text: screen.name}),
          h("button", {class: "btn small primary", type: "button", text: "Cast the quiz here", disabled: !screen.ready,
            title: screen.ready ? "Show this room on " + screen.name : "That screen is not answering just now", onclick: (event) => cast(screen, event.currentTarget)}))));
      } catch (error) {
        status.textContent = error.status === 401 || error.status === 403
          ? "To cast to a SmoothCast screen, join the SmoothCast room on this phone first. The address below works on any TV meanwhile."
          : "Could not reach SmoothCast's screens just now. The address below still works.";
      }
    };
    const qr = qrSvg(link);
    sheet("Show on the TV",
      h("p", {class: "muted", text: "Everyone answers on their own phone. The TV shows the question, the clock, who has answered, the right answer and the scores."}),
      h("span", {class: "eyebrow", text: "SmoothCast screens"}), status, list,
      h("span", {class: "eyebrow", text: "Any TV or laptop browser"}),
      h("div", {class: "share"}, qr ? h("div", {class: "qr"}, qr) : null, h("div", {class: "stack"},
        h("p", {class: "muted small", text: "Open this address on the TV. It only watches; nobody can answer from it."}),
        h("code", {class: "addr", translate: "no", text: link}),
        h("button", {class: "btn small", type: "button", text: "Copy the TV address", onclick: () => copyText(link, "TV address copied.")}))));
    load();
  };

  // What happened to me on this question, in one line: place, fastest finger, and when the game moves on.
  const myLine = (mine) => {
    const ranked = snap.players.slice().sort((a, b) => b.score - a.score);
    const place = 1 + ranked.filter((p) => p.score > mine.score).length;
    const level = ranked.filter((p) => p.score === mine.score).length > 1;
    const parts = [place === 1 ? (level ? "You share the lead" : "You are in the lead") : "You are " + place + (["th", "st", "nd", "rd"][place] || "th") + " of " + ranked.length];
    if (snap.fastest && snap.fastest.name === mine.name && mine.correct) parts.push("⚡ fastest finger");
    if (snap.auto_advance && snap.advance_in_ms !== null && !snap.is_host) parts.push("next in " + Math.max(1, Math.ceil(snap.advance_in_ms / 1000)) + "s");
    return parts.join(" · ");
  };
  const autoText = () => (snap.auto_advance && snap.advance_in_ms !== null ? " · auto in " + Math.max(1, Math.ceil(snap.advance_in_ms / 1000)) + "s" : "");

  const rosterChips = () => snap.players.slice().sort((a, b) => b.score - a.score).map((p) => h("div", {class: "score-chip" + (p.id === seat.playerId ? " me" : "")},
    avatar(p.name), h("span", {text: p.name}), h("b", {text: fmt(p.score)}),
    snap.revealed && p.gained ? h("span", {class: "plus", text: "+" + p.gained}) : snap.state === "playing" && !snap.revealed && p.answered ? h("span", {class: "tick", text: "✓"}) : null));

  // ---- lobby ----
  const lobby = () => {
    const host = snap.is_host;
    const players = h("div", {class: "list"}), nearby = h("div", {class: "list"}), summary = h("p", {class: "muted small"}), count = h("span", {class: "pill"});
    const ready = h("button", {class: "btn wide", type: "button", onclick: () => act("ready", {ready: !(me() && me().ready)})});
    const start = h("button", {class: "btn primary wide", type: "button", text: "Start the game", onclick: () => act("start", {round: snap.round})});
    let known = [];
    const loadNearby = async () => {
      if (!host) return;
      try { known = ((await api("GET", "/presence")).players || []).filter((p) => p.id !== presence.id); } catch (_) { known = []; }
      paint();
    };
    paint = () => {
      players.replaceChildren(...snap.players.map((p) => h("div", {class: "item"}, avatar(p.name),
        h("span", {class: "grow"}, h("b", {text: p.name}), p.is_host_player ? h("span", {class: "small muted", text: "  host"}) : null),
        h("span", {class: "dot" + (p.ready ? " on" : ""), title: p.ready ? "Ready" : "Not ready yet"}),
        host && !p.is_host_player ? h("button", {class: "icon-btn", type: "button", "aria-label": "Remove " + p.name, text: "✕", onclick: () => act("remove", {player_id: p.id})}) : null)));
      count.textContent = snap.players.length + " / 12";
      summary.textContent = snap.players.length === 1 ? "Just you so far. Share the code." : snap.ready_count + " of " + snap.players.length + " ready.";
      ready.textContent = me() && me().ready ? "Not ready after all" : "I'm ready";
      ready.classList.toggle("primary", !(me() && me().ready));
      const inRoom = new Set(snap.players.map((p) => p.name.toLowerCase()));
      const others = known.filter((p) => !inRoom.has(p.name.toLowerCase()));
      nearby.replaceChildren(...(others.length ? [h("span", {class: "eyebrow", text: "Also on this Wi-Fi"})] : []), ...others.map((p) =>
        h("div", {class: "item"}, avatar(p.name), h("span", {class: "grow", text: p.name}),
          h("button", {class: "btn small", type: "button", text: "Invite", onclick: async (event) => { const button = event.currentTarget; button.disabled = true;
            const ok = await act("invite", {target_id: p.id}); button.textContent = ok ? "Invited" : "Invite"; if (!ok) button.disabled = false; }}))));
    };
    const link = snap.join_url || "";
    const qr = link ? qrSvg(link) : null;
    show(
      h("section", {class: "card stack"}, h("span", {class: "eyebrow", text: snap.round > 1 ? "Round " + snap.round + " · same room" : "Room code"}),
        h("div", {class: "code-big", translate: "no", text: seat.code}),
        h("div", {class: "share"}, qr ? h("div", {class: "qr"}, qr) : null,
          h("div", {class: "stack"},
            h("p", {class: "muted small", text: link ? "Scan the code, or open SuperQuiz from SmoothCast's Settings and type it in. Same Wi-Fi only."
              : "Open SuperQuiz on another device on this Wi-Fi and type the code."}),
            link ? h("button", {class: "btn small", type: "button", text: "Copy the join link", onclick: () => copyText(link, "Join link copied.")}) : null,
            h("button", {class: "btn small", type: "button", text: "📺 Show on the TV", onclick: tvSheet}),
            h("p", {class: "dim small", text: snap.question_count + " questions" + (snap.timer_seconds ? " · " + snap.timer_seconds + "s each" : " · no clock") + (snap.auto_advance ? " · hands-free" : "")})))),
      h("section", {class: "card stack"}, h("div", {class: "row"}, h("h2", {class: "grow", text: "In the room"}), count), players, summary, nearby),
      h("div", {class: "actions"},
        host ? h("button", {class: "btn danger", type: "button", text: "Close room", onclick: async () => { if (await act("close", {})) ended("Room closed", "Thanks for hosting."); }})
          : h("button", {class: "btn ghost", type: "button", text: "Leave", onclick: async () => { await act("leave", undefined, true); leaveLocal(); home(); }}),
        host ? start : ready));
    paint(); loadNearby(); every(6000, loadNearby);
    if (host && castLobby === seat.code) {
      castLobby = "";
      tvSheet();
    }
  };

  // ---- a question ----
  const playing = () => {
    const q = snap.question || {};
    const mine = me();
    const total = snap.question_count, index = snap.question_index;
    const roster = h("div", {class: "scores"}), status = h("div", {}), hostBar = h("div", {class: "actions"});
    const NS = "http://www.w3.org/2000/svg";
    const ring = h("div", {class: "ring", "aria-hidden": "true"}), ringText = h("b", {});
    let fill = null;
    if (snap.timer_seconds && !snap.revealed) {
      const svg = document.createElementNS(NS, "svg"); svg.setAttribute("viewBox", "0 0 60 60");
      const track = document.createElementNS(NS, "circle"); fill = document.createElementNS(NS, "circle");
      for (const c of [track, fill]) { c.setAttribute("cx", "30"); c.setAttribute("cy", "30"); c.setAttribute("r", "26"); }
      track.setAttribute("class", "track"); fill.setAttribute("class", "fill"); fill.setAttribute("stroke-dasharray", "163.4");
      svg.append(track, fill); ring.append(svg, ringText);
    }
    let options = q.type === "true_false" ? ["True", "False"] : (q.options || []);
    const typed = q.type === "short_answer";
    let sent = mine && mine.answered ? "sent" : "";
    const submit = async (text) => {
      if (sent || snap.revealed) return;
      sent = text; sfx.tap(); paintAnswers();
      try { await post("answer", {answer: text, question_index: index, round: snap.round}); announce("Answer locked in."); }
      catch (error) { sent = ""; toast(error.message); }
      poll();
    };
    const answers = h("div", {class: "answers" + (!typed && options.every((o) => String(o).length <= 28) ? " grid" : ""), role: "group", "aria-label": "Answers"});
    const input = h("input", {class: "input grow", maxlength: "200", placeholder: "Type your answer", autocomplete: "off", "aria-label": "Your answer"});
    const paintAnswers = () => {
      // Recover a lock whose POST reached the server but whose receipt was lost.
      if (!sent && me() && me().answered) sent = "sent";
      if (typed) {
        const done = !!sent || snap.revealed;
        input.disabled = done;
        answers.className = "typed";
        if (!answers.firstChild) {
          answers.append(input, h("button", {class: "btn primary", type: "button", text: "Lock in", onclick: () => { const text = input.value.trim(); if (text) submit(text); }}));
          input.addEventListener("keydown", (event) => { if (event.key === "Enter" && input.value.trim()) submit(input.value.trim()); });
        }
        answers.lastChild.disabled = done;
        return;
      }
      answers.replaceChildren(...options.map((text, i) => {
        const pickedBy = snap.revealed ? snap.players.filter((p) => p.answer !== null && p.answer !== undefined && String(p.answer).toLowerCase() === String(text).toLowerCase()) : [];
        const isRight = snap.revealed && String(q.answer).toLowerCase() === String(text).toLowerCase();
        const myPick = (snap.revealed && mine && mine.answer !== null && String(mine.answer).toLowerCase() === String(text).toLowerCase()) || sent === text;
        return h("button", {class: "ans" + (isRight ? " right" : snap.revealed && myPick ? " wrong" : myPick ? " picked" : ""), type: "button",
          disabled: !!sent || snap.revealed, onclick: () => submit(text)},
          h("span", {class: "key", text: "ABCD"[i] || "•"}), h("span", {text}),
          pickedBy.length ? h("span", {class: "who-picked"}, pickedBy.slice(0, 6).map((p) => avatar(p.name))) : null);
      }));
    };
    paint = () => {
      roster.replaceChildren(...rosterChips());
      if (snap.revealed) {
        const right = mine && mine.correct;
        const link = safeLink(q.source_url);
        status.replaceChildren(h("div", {class: "fb " + (right ? "good" : "poor")},
          right && mine.gained ? h("span", {class: "pts", text: "+" + mine.gained}) : null,
          h("b", {text: right ? (mine.streak >= 3 ? mine.streak + " in a row!" : "Correct!") : mine && mine.answered ? "Not quite." : "No answer in time."}),
          h("span", {text: "The answer: " + q.answer}),
          mine ? h("span", {class: "mine small", text: myLine(mine)}) : null,
          q.explanation ? h("p", {class: "muted small", text: q.explanation}) : null,
          link ? h("a", {class: "small", href: link, target: "_blank", rel: "noopener noreferrer", text: "Read more at " + sourceLabel(q) + " ↗"}) : null));
      } else if (sent) {
        status.replaceChildren(h("div", {class: "wait", text: "Locked in. " + snap.answered_count + " of " + snap.players.length + " answered."}));
      } else {
        status.replaceChildren(h("p", {class: "muted small", text: snap.answered_count + " of " + snap.players.length + " answered."}));
      }
      if (snap.is_host) {
        const left = Math.ceil((snap.reveal_remaining_ms || 0) / 1000);
        hostBar.replaceChildren(
          h("button", {class: "btn danger small", type: "button", text: "End", onclick: async () => { if (confirmLeave() && await act("close", {})) ended("Room closed", "Thanks for hosting."); }}),
          snap.revealed ? h("button", {class: "btn primary", type: "button", disabled: left > 0, text: left > 0 ? "Next in " + left + "…" : (index + 1 >= total ? "Show the results" : "Next question") + autoText(),
              onclick: () => act("next", {round: snap.round})})
            : h("button", {class: "btn", type: "button", text: "Reveal now", onclick: () => act("reveal", {round: snap.round})}));
      }
      paintAnswers();
    };
    show(
      h("div", {class: "hud"}, h("div", {class: "bar"}, h("i", {style: {width: (100 * (index + 1) / total) + "%"}})),
        h("span", {class: "pill", text: (index + 1) + " / " + total}), h("span", {class: "pill", translate: "no", text: seat.code}),
        snap.finale ? h("span", {class: "pill finale", title: "The last question counts double", text: "Finale ×2"}) : null),
      roster,
      h("article", {class: "qcard"}, fill ? ring : null,
        h("div", {class: "qmeta"}, h("span", {class: "tag", text: (TOPIC_EMOJI[q.category] || "") + " " + (q.category || "General")}),
          h("span", {class: "tag " + (q.difficulty || "medium"), text: q.difficulty || "medium"}), h("span", {class: "tag src", text: sourceLabel(q)})),
        h("h2", {class: "qtext", tabindex: "-1", text: q.question || ""})),
      answers, status, reactBar(), snap.is_host ? hostBar : null);
    paint();
    if (typed && !sent && !snap.revealed) input.focus({preventScroll: true});
    if (snap.revealed && celebrated !== index) {
      celebrated = index;
      if (mine && mine.correct) { sfx.right(); buzz(30); if (mine.streak && mine.streak % 5 === 0) confetti(60); } else { sfx.wrong(); }
    }
    if (fill) {
      lastTick = snap.timer_seconds + 1;
      const tick = setInterval(() => {
        const left = Math.max(0, deadline - performance.now()), whole = Math.ceil(left / 1000);
        fill.setAttribute("stroke-dashoffset", String(163.4 * (1 - left / (snap.timer_seconds * 1000))));
        ringText.textContent = String(whole); ring.classList.toggle("low", whole <= 5);
        if (whole <= 5 && whole < lastTick && whole > 0 && !sent) sfx.tick();
        lastTick = whole;
      }, 100);
      onLeave(() => clearInterval(tick));
    }
    const keys = (event) => {
      if (typed || sent || snap.revealed || layer.firstChild || event.metaKey || event.ctrlKey || event.altKey) return;
      const key = event.key.toLowerCase(), slot = "1234".indexOf(key) >= 0 ? "1234".indexOf(key) : "abcd".indexOf(key);
      if (slot >= 0 && options[slot]) { event.preventDefault(); submit(options[slot]); }
    };
    document.addEventListener("keydown", keys); onLeave(() => document.removeEventListener("keydown", keys));
  };

  // ---- the end ----
  const finished = () => {
    const ranked = snap.players.slice().sort((a, b) => b.score - a.score);
    const mine = me(), place = mine ? ranked.findIndex((p) => p.id === seat.playerId) + 1 : 0;
    const review = h("details", {class: "fold"}, h("summary", {text: "Review the answers"}), h("div", {class: "list"}, h("div", {class: "wait", text: "Loading…"})));
    review.addEventListener("toggle", async () => {
      if (!review.open || review.dataset.loaded) return;
      try {
        const data = await api("GET", path + "/review", undefined, headers); review.dataset.loaded = "1";
        review.lastChild.replaceChildren(...data.cards.map((card) => {
          const result = card.entry ? card.entry.result : "";
          const link = safeLink(card.source_url);
          return h("div", {class: "review " + (result === "correct" ? "good" : result ? "poor" : "")}, h("p", {text: card.index + ". " + card.prompt}),
            h("small", {text: (card.entry ? (card.entry.answer === null ? "no answer" : card.entry.answer) + (result === "correct" ? " ✓ · " : " ✗ · ") : "") + "answer: " + card.correct_answer}),
            card.explanation ? h("small", {text: card.explanation}) : null,
            link ? h("a", {class: "small", href: link, target: "_blank", rel: "noopener noreferrer", text: (card.source || "Source") + " ↗"}) : null);
        }));
      } catch (error) { review.lastChild.replaceChildren(h("p", {class: "muted small", text: error.message})); }
    });
    const counted = seat.code + ":" + snap.round;
    if (mine && store.get("partyCounted", "") !== counted) {
      store.set("partyCounted", counted);
      stats.games += 1; stats.answered += snap.question_count; stats.correct += mine.correct_count || 0;
      stats.bestStreak = Math.max(stats.bestStreak, mine.best_streak || 0); store.set("stats", stats);
    }
    sfx.win(); confetti(place === 1 ? 180 : 90);
    paint = () => {};
    show(
      h("section", {class: "card stack"}, h("span", {class: "eyebrow", text: place === 1 ? "You won!" : place ? "You finished " + place + (["th", "st", "nd", "rd"][place] || "th") : "Final scores"}),
        podium(ranked.map((p) => ({name: p.name, score: p.score}))),
        h("div", {class: "list"}, ranked.map((p, i) => h("div", {class: "item"}, h("span", {class: "rank", text: String(i + 1)}), avatar(p.name),
          h("span", {class: "grow", text: p.name + (p.id === seat.playerId ? " (you)" : "")}),
          h("span", {class: "small muted", text: (p.correct_count || 0) + " right · 🔥" + (p.best_streak || 0)}), h("span", {class: "val", text: fmt(p.score)}))))),
      review,
      snap.is_host ? null : h("div", {class: "wait", text: "The host can start another round in this room."}),
      h("div", {class: "actions"},
        snap.is_host ? h("button", {class: "btn danger", type: "button", text: "Close room", onclick: async () => { if (await act("close", {})) ended("Room closed", "Thanks for hosting."); }})
          : h("button", {class: "btn", type: "button", text: "Home", onclick: () => { leaveLocal(); home(); }}),
        h("button", {class: "btn", type: "button", text: "Share", onclick: () => copyText("SuperQuiz party: " + ranked.map((p, i) => (i + 1) + ". " + p.name + " " + fmt(p.score)).join(", "), "Result copied.")}),
        snap.is_host ? h("button", {class: "btn primary", type: "button", text: "Play again", onclick: async (event) => {
          const button = event.currentTarget; button.disabled = true; button.textContent = "Dealing…";
          if (!await act("replay", {round: snap.round})) { button.disabled = false; button.textContent = "Play again"; } }}) : null));
  };

  const render = () => {
    const key = [snap.state, snap.round, snap.question_index, snap.revealed].join("|");
    if (key !== screenKey) {
      screenKey = key;
      if (snap.state === "waiting") lobby(); else if (snap.state === "playing") playing(); else finished();
    } else { paint(); }
  };

  let activePoll = null;
  async function poll() {
    if (stopped || activePoll) return;
    const request = {controller: typeof AbortController === "function" ? new AbortController() : null};
    activePoll = request;
    const limit = setTimeout(() => {
      if (activePoll !== request) return;
      activePoll = null;
      if (request.controller) request.controller.abort();
      if (!stopped && !offline) { offline = true; toast("Reconnecting to the room…"); }
    }, 5000);
    let fresh;
    try {
      fresh = await api("GET", path, undefined, headers, request.controller && request.controller.signal);
      if (!fresh || !Array.isArray(fresh.players)) throw new Error("Incomplete room update");
    } catch (error) {
      if (stopped || activePoll !== request) return;
      if (error.status === 404) return ended("This room has ended", "The host closed it, or it sat idle for too long.");
      if (error.status === 403) return ended("You're no longer in this room", "The host may have removed you. You can join again with the code.");
      if (!offline) { offline = true; toast("Reconnecting to the room…"); }
      return;
    } finally {
      clearTimeout(limit);
      if (activePoll !== request) fresh = null;
      else activePoll = null;
    }
    if (stopped || !fresh) return;
    if (offline) toast("Back in the room.");
    offline = false; snap = fresh;
    if (snap.time_remaining_ms !== null && snap.time_remaining_ms !== undefined) deadline = performance.now() + snap.time_remaining_ms;
    render();
    // Only the server runs hands-free transitions. Manual rooms wait for host actions.
  }
  timer = setInterval(poll, 1200);
  show(h("div", {class: "wait", text: "Joining room " + seat.code + "…"}));
  poll();
}

// ---- boot ----
savePrefs(); paintLive();
(async () => {
  const wanted = (new URLSearchParams(location.search).get("room") || "").replace(/[^a-z0-9]/gi, "").toUpperCase().slice(0, 12);
  const saved = store.get("party", null);
  // A refresh of the original QR link should resume the same seat, even mid-round.
  if (saved && saved.code && (!wanted || wanted === saved.code) && (saved.playerId || saved.hostToken)) {
    enterRoom(saved);
    return;
  }
  if (wanted) { home(); needName(() => joinRoom(wanted)); return; }
  await loadSources();
  home();
  if (!profile.name) askName();
})();
</script>
</body>
</html>"""
