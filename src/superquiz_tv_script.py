"""Page script for the SuperQuiz TV board (#9715). See ``superquiz_tv_page``."""
from __future__ import annotations

PART = r""""use strict";
// SuperQuiz TV board: watches one room and shows it large. It never answers, hosts or holds a secret.
const API = "/superquiz/api";
const params = new URLSearchParams(location.search);
const fromScreen = params.get("from") === "screen";
const cleanCode = (value) => String(value || "").replace(/[^a-z0-9]/gi, "").toUpperCase().slice(0, 12);
const stage = document.getElementById("stage"), note = document.getElementById("note");
const TONES = ["#32CFDB", "#42A6FF", "#F5C451", "#7EE0A2", "#FFB4A9", "#BEC9D3"];
const SHAPES = ["M12 3 22 21H2z", "M12 2 22 12 12 22 2 12z", "M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20z", "M3 3h18v18H3z"];
const NS = "http://www.w3.org/2000/svg";
const reduced = matchMedia("(prefers-reduced-motion: reduce)").matches;

const h = (tag, props, ...kids) => {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "text") el.textContent = value;
    else if (key === "class") el.className = value;
    else if (key === "style") Object.assign(el.style, value);
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else el.setAttribute(key, value === true ? "" : value);
  }
  setKids(el, kids, true);
  return el;
};
// Works on TV browsers from about 2017: neither Array.flat nor the replace-children call exists there.
function setKids(el, kids, keep) {
  if (!keep) while (el.firstChild) el.removeChild(el.firstChild);
  const add = (kid) => { if (Array.isArray(kid)) kid.forEach(add); else if (kid) el.appendChild(typeof kid === "string" ? document.createTextNode(kid) : kid); };
  add(kids);
}
const toneFor = (name) => { let n = 0; for (const ch of String(name)) n = (n * 31 + ch.codePointAt(0)) >>> 0; return TONES[n % TONES.length]; };
const avatar = (name) => h("span", {class: "avatar", style: {background: toneFor(name)}, "aria-hidden": "true",
  text: (Array.from(String(name || "?").trim())[0] || "?").toUpperCase()});
const same = (a, b) => String(a || "").trim().toLowerCase() === String(b || "").trim().toLowerCase();
const show = (...nodes) => { setKids(stage, nodes); };

// ---- sound: synthesised, off until someone presses a key or button (browsers require that) ----
let audio = null, soundOn = false;
const soundButton = document.getElementById("sound");
const tone = (freq, at, length, gain, type) => {
  if (!soundOn || !audio) return;
  const osc = audio.createOscillator(), amp = audio.createGain(), start = audio.currentTime + at;
  osc.type = type || "sine"; osc.frequency.value = freq;
  amp.gain.setValueAtTime(0.0001, start); amp.gain.exponentialRampToValueAtTime(gain || 0.12, start + 0.02);
  amp.gain.exponentialRampToValueAtTime(0.0001, start + length);
  osc.connect(amp).connect(audio.destination); osc.start(start); osc.stop(start + length + 0.05);
};
const sfx = {
  join: () => tone(660, 0, 0.14, 0.08),
  question: () => { tone(392, 0, 0.12); tone(523, 0.1, 0.18); },
  tick: () => tone(880, 0, 0.06, 0.07, "square"),
  reveal: () => { tone(523, 0, 0.16); tone(659, 0.12, 0.16); tone(784, 0.24, 0.3); },
  react: () => tone(1175, 0, 0.08, 0.05),
  finale: () => { [392, 392, 392, 523].forEach((f, i) => tone(f, i * 0.14, i === 3 ? 0.5 : 0.1, 0.14, "sawtooth")); },
  finish: () => { [523, 659, 784, 1047, 784, 1047].forEach((f, i) => tone(f, i * 0.16, 0.3, 0.14, "triangle")); },
};
const setSound = (on) => {
  soundOn = on;
  if (on && !audio) { try { audio = new (window.AudioContext || window.webkitAudioContext)(); } catch (_) { soundOn = false; } }
  if (on && audio && audio.state === "suspended") audio.resume().catch(() => {});
  soundButton.textContent = soundOn ? "Sound on" : "Sound off"; soundButton.setAttribute("aria-pressed", String(soundOn));
  if (soundOn) sfx.join();
};
soundButton.addEventListener("click", () => setSound(!soundOn));

// ---- confetti ----
const canvas = document.getElementById("confetti");
const confetti = () => {
  if (reduced) return;
  const ctx = canvas.getContext("2d"); canvas.hidden = false;
  canvas.width = innerWidth; canvas.height = innerHeight;
  const bits = Array.from({length: 180}, () => ({x: Math.random() * canvas.width, y: -20 - Math.random() * canvas.height * 0.5,
    vx: (Math.random() - 0.5) * 4, vy: 2 + Math.random() * 5, r: 4 + Math.random() * 7, c: TONES[Math.floor(Math.random() * TONES.length)], a: Math.random() * 6}));
  const until = performance.now() + 6000;
  const frame = (now) => {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    for (const b of bits) { b.x += b.vx; b.y += b.vy; b.a += 0.12; ctx.save(); ctx.translate(b.x, b.y); ctx.rotate(b.a); ctx.fillStyle = b.c; ctx.fillRect(-b.r / 2, -b.r / 2, b.r, b.r * 0.6); ctx.restore(); }
    if (now < until) requestAnimationFrame(frame); else { ctx.clearRect(0, 0, canvas.width, canvas.height); canvas.hidden = true; }
  };
  requestAnimationFrame(frame);
};

// ---- the room ----
let code = cleanCode(params.get("room")), snap = null, screenKey = "", timer = 0, deadline = 0, advanceAt = 0, lastTick = 0, lastReaction = 0, firstReactions = true;
let before = {}, standings = {}, seatCount = 0, failures = 0, held = "", returnTimer = 0, introTimer = 0, paint = () => {};
const roomChip = document.getElementById("roomChip"), progress = document.getElementById("progress"), leave = document.getElementById("leave");

const api = async (path) => {
  const options = {cache: "no-store", credentials: "same-origin"};
  if (activePoll && activePoll.controller && path.endsWith("/board")) options.signal = activePoll.controller.signal;
  const response = await fetch(API + path, options);
  let data = null; try { data = await response.json(); } catch (_) { data = null; }
  if (!response.ok) { const error = new Error((data && data.error) || "Something went wrong."); error.status = response.status; throw error; }
  return data || {};
};

const backToScreen = () => location.assign("/screen");
let activePoll = null;
const stop = () => {
  if (activePoll && activePoll.controller) activePoll.controller.abort();
  activePoll = null;
  clearInterval(timer); timer = 0; clearTimeout(returnTimer); snap = null; screenKey = ""; roomChip.hidden = true; progress.hidden = true; leave.hidden = true; };

const enter = (message) => {
  stop(); code = "";
  history.replaceState(null, "", location.pathname + (fromScreen ? "?from=screen" : ""));
  const error = h("div", {class: "error", role: "alert", text: message || ""});
  const input = h("input", {type: "text", inputmode: "latin", maxlength: "12", autocomplete: "off", autocapitalize: "characters", spellcheck: "false",
    "aria-label": "Room code", placeholder: "CODE"});
  const rooms = h("div", {class: "rooms"});
  const go = (value) => { const wanted = cleanCode(value); if (wanted.length < 4) { error.textContent = "Type the room code shown on the phone that started the quiz."; return; } watch(wanted); };
  input.addEventListener("keydown", (event) => { if (event.key === "Enter") go(input.value); });
  show(h("section", {class: "enter"}, h("h1", {text: "Put a quiz on this screen"}),
    h("p", {text: "Start a party quiz on a phone, then type its room code here. Everyone answers on their own phone; this screen shows the question, the clock and the scores."}),
    input, h("button", {class: "btn primary", type: "button", text: "Show this room", onclick: () => go(input.value)}), error, rooms));
  input.focus();
  api("/rooms").then((data) => {
    const open = (data.rooms || []).slice(0, 6);
    setKids(rooms, [open.length ? h("span", {class: "note", text: "Waiting to start on this Wi-Fi:"}) : null,
      open.map((room) => h("button", {class: "btn", type: "button", text: room.host_name + "'s room · " + room.code, onclick: () => watch(room.code)}))]);
  }).catch(() => {});
};

const watch = (wanted) => {
  stop(); code = wanted; failures = 0; lastReaction = 0; firstReactions = true; before = {}; standings = {}; seatCount = 0;
  history.replaceState(null, "", location.pathname + "?room=" + code + (fromScreen ? "&from=screen" : ""));
  document.getElementById("roomCode").textContent = code; roomChip.hidden = false; leave.hidden = false;
  show(h("div", {class: "note", text: "Finding room " + code + "…"}));
  timer = setInterval(poll, 1000); poll();
};
leave.addEventListener("click", () => enter(""));
const back = document.getElementById("back");
back.hidden = !fromScreen; back.addEventListener("click", backToScreen);

function lostContact() {
  failures += 1;
  if (failures === 3) {
    held = note.textContent;
    note.textContent = "Lost touch with SmoothCast. Reconnecting… Keep playing on your phones.";
  }
}

async function poll() {
  if (!code || activePoll) return;
  const asked = code;
  const request = {controller: typeof AbortController === "function" ? new AbortController() : null};
  activePoll = request;
  const limit = setTimeout(() => {
    if (activePoll !== request) return;
    activePoll = null;
    if (request.controller) request.controller.abort();
    lostContact();
  }, 5000);
  let fresh;
  try {
    fresh = await api("/rooms/" + encodeURIComponent(asked) + "/board");
    if (!fresh || !Array.isArray(fresh.players)) throw new Error("Incomplete board");
  } catch (error) {
    if (activePoll !== request) return;
    if (error.status === 404) return gone();
    lostContact();
    return;
  } finally {
    clearTimeout(limit);
    if (activePoll !== request) fresh = null;
    else activePoll = null;
  }
  if (!fresh || asked !== code) return;
  if (failures) { if (failures >= 3) note.textContent = held; failures = 0; }
  snap = fresh;
  if (snap.time_remaining_ms !== null && snap.time_remaining_ms !== undefined) deadline = performance.now() + snap.time_remaining_ms;
  if (snap.advance_in_ms !== null && snap.advance_in_ms !== undefined) advanceAt = performance.now() + snap.advance_in_ms;
  react(snap.reactions || []);
  render();
}

const gone = () => {
  stop();
  show(h("section", {class: "enter"}, h("h1", {text: "That room has ended"}), h("p", {text: "The quiz was closed, or the code is not right. Start another on a phone."}),
    h("button", {class: "btn primary", type: "button", text: "Type another code", onclick: () => enter("")}),
    fromScreen ? h("p", {class: "note", text: "Going back to the SmoothCast screen in a few seconds."}) : null));
  if (fromScreen) returnTimer = setTimeout(backToScreen, 12000);
};

const react = (list) => {
  const fresh = list.filter((r) => r.seq > lastReaction);
  if (list.length) lastReaction = Math.max(lastReaction, ...list.map((r) => r.seq));
  if (firstReactions) { firstReactions = false; return; }   // do not replay what was sent before this screen arrived
  fresh.slice(-8).forEach((r, i) => setTimeout(() => {
    const el = h("div", {class: "float", style: {left: (8 + Math.random() * 78) + "vw"}}, h("span", {text: r.emoji}), h("small", {text: r.name}));
    document.body.append(el); sfx.react(); setTimeout(() => el.remove(), 3400);
  }, i * 160));
};

const render = () => {
  const key = [snap.state, snap.round, snap.question_index, snap.revealed].join("|");
  if (key !== screenKey) {
    screenKey = key;
    progress.hidden = snap.state !== "playing";
    clearTimeout(introTimer);
    if (snap.state === "waiting") lobby(); else if (snap.state === "playing") intro(); else finished();
  }
  paint();
};

// ---- lobby ----
const lobby = () => {
  const link = snap.join_url || (location.origin + "/superquiz/?room=" + code);
  const qr = snap.lan_enabled && (snap.lan_address_available ||
    !["localhost", "127.0.0.1", "[::1]"].includes(location.hostname)) ? qrSvg(link) : null;
  const seats = h("div", {class: "seat-grid"}), heading = h("h2", {});
  paint = () => {
    if (snap.players.length > seatCount && seatCount) sfx.join();
    seatCount = snap.players.length; seats.classList.toggle("many", seatCount > 6);
    heading.textContent = snap.players.length === 1 ? "1 player in. Who's next?" : snap.players.length + " players in · " + snap.ready_count + " ready";
    setKids(seats, snap.players.map((p) => h("div", {class: "seat" + (p.ready ? " ready" : "")}, avatar(p.name),
      h("span", {class: "name", text: p.name}), h("span", {class: "grow"}), h("span", {class: "dot", title: p.ready ? "Ready" : "Not ready yet"}))));
  };
  note.textContent = snap.question_count + " questions" + (snap.timer_seconds ? " · " + snap.timer_seconds + " seconds each" : " · no clock") + " · the game starts from the phone that made the room";
  show(h("section", {class: "lobby"},
    h("div", {class: "join"}, qr ? h("div", {class: "qr"}, qr) : null, h("div", {class: "code", translate: "no", text: code}),
      h("p", {class: "how", text: qr ? "Scan with your phone camera, or open SuperQuiz in SmoothCast and type the code. Same Wi-Fi."
        : snap.lan_enabled ? "Open SuperQuiz on the same Wi-Fi and enter this code." : "Enable LAN access in SmoothCast and reopen the room for phone play."})),
    h("div", {class: "seats"}, heading, seats)));
};

// ---- "next up": a beat before each question, skipped when this screen arrives late ----
const intro = () => {
  const q = snap.question || {};
  const late = snap.timer_seconds && snap.time_remaining_ms !== null && snap.time_remaining_ms < snap.timer_seconds * 1000 - 2500;
  if (snap.revealed || reduced || late) return playing();
  progress.textContent = "Question " + (snap.question_index + 1) + " of " + snap.question_count; paint = () => {};
  note.textContent = "Get your phone ready";
  show(h("section", {class: "intro" + (snap.finale ? " finale" : "")},
    h("div", {class: "eyebrow", text: snap.finale ? "Finale · double points" : snap.question_index === 0 ? "Here we go · question 1" : "Question " + (snap.question_index + 1)}),
    h("h1", {text: q.category || "Next question"}),
    h("p", {text: snap.finale ? "Everything can still change." : (q.difficulty ? String(q.difficulty).charAt(0).toUpperCase() + String(q.difficulty).slice(1) : "")})));
  if (snap.finale) sfx.finale(); else sfx.question();
  introTimer = setTimeout(() => { if (snap && snap.state === "playing") { playing(); paint(); } }, 1300);
};

// ---- a question ----
const playing = () => {
  const q = snap.question || {};
  const typed = q.type === "short_answer";
  const options = typed ? [] : q.type === "true_false" ? ["True", "False"] : (q.options || []);
  const ring = h("div", {class: "ring", "aria-hidden": "true"}), ringText = h("b", {});
  let fill = null;
  if (snap.timer_seconds && !snap.revealed) {
    const svg = document.createElementNS(NS, "svg"); svg.setAttribute("viewBox", "0 0 60 60");
    const track = document.createElementNS(NS, "circle"); fill = document.createElementNS(NS, "circle");
    for (const c of [track, fill]) { c.setAttribute("cx", "30"); c.setAttribute("cy", "30"); c.setAttribute("r", "26"); }
    track.setAttribute("class", "track"); fill.setAttribute("class", "fill"); fill.setAttribute("stroke-dasharray", "163.4");
    svg.append(track, fill); ring.append(svg, ringText);
  }
  const tiles = h("div", {class: "tiles" + (typed ? " typed" : "") + (snap.revealed ? " revealed" : "")});
  const whoBoxes = [], shareBars = [];
  if (typed) {
    tiles.append(h("div", {class: "tile typed" + (snap.revealed ? " right" : "")},
      h("span", {text: snap.revealed ? String(q.answer || "") : "Type your answer on your phone"})));
  } else {
    options.forEach((text, i) => {
      const svg = document.createElementNS(NS, "svg"); svg.setAttribute("viewBox", "0 0 24 24"); svg.setAttribute("class", "shape"); svg.setAttribute("aria-hidden", "true");
      const path = document.createElementNS(NS, "path"); path.setAttribute("d", SHAPES[i % SHAPES.length]); svg.append(path);
      const who = h("span", {class: "who"}), share = h("i", {class: "share", "aria-hidden": "true"}); whoBoxes.push(who); shareBars.push(share);
      tiles.append(h("div", {class: "tile" + (String(text).length > 22 ? " wordy" : "") + (snap.revealed && same(text, q.answer) ? " right" : "")},
        svg, h("span", {class: "label"}, h("span", {text: ("ABCD"[i] || "") + " · " + text}), who), share));
    });
  }
  const answered = h("div", {class: "answered"}), callout = h("div", {class: "callout"});
  const explain = snap.revealed && q.explanation ? h("p", {class: "explain", text: q.explanation}) : null;
  const text = String(q.question || "");
  progress.textContent = "Question " + (snap.question_index + 1) + " of " + snap.question_count;
  note.textContent = snap.revealed ? (snap.auto_advance ? "Next question…" : "Next question comes from the phone that made the room") : "Answer on your phone";
  const board = snap.revealed ? rankBoard() : null;
  if (snap.revealed) { sfx.reveal(); calls(callout); } else { lastTick = 0; }

  paint = () => {
    setKids(answered, snap.players.map((p) => {
      const state = snap.revealed ? (p.correct ? " good" : " miss") : (p.answered ? " in" : "");
      return h("span", {class: "pill" + state}, h("span", {text: p.name}),
        snap.revealed ? h("span", {class: "plus", text: p.correct ? "+" + (p.gained || 0) : (p.answered ? "✕" : "–")}) : (p.answered ? h("span", {text: "✓"}) : null));
    }));
    if (snap.revealed && !typed) options.forEach((option, i) => {
      const chose = snap.players.filter((p) => same(p.answer, option));
      const part = snap.players.length ? Math.round(100 * chose.length / snap.players.length) : 0;
      whoBoxes[i].textContent = (chose.length ? part + "% · " : "") + chose.map((p) => p.name).slice(0, 6).join(", ");
      shareBars[i].style.width = part + "%";
    });
    if (snap.revealed && snap.auto_advance && snap.advance_in_ms !== null) {
      const wait = Math.max(0, Math.ceil((advanceAt - performance.now()) / 1000));
      note.textContent = wait > 0 ? "Next question in " + wait + "…" : "Next question…";
    }
    if (fill) {
      const left = Math.max(0, (deadline - performance.now()) / 1000), whole = Math.ceil(left);
      fill.setAttribute("stroke-dashoffset", String(163.4 * (1 - Math.min(1, left / snap.timer_seconds))));
      ringText.textContent = String(whole); ring.classList.toggle("low", left <= 5);
      if (whole <= 5 && whole > 0 && whole !== lastTick) { lastTick = whole; sfx.tick(); }
    }
  };
  show(h("section", {class: "play" + (board ? " has-board" : "")},
    h("div", {class: "qhead"}, h("div", {}, h("div", {class: "eyebrow" + (snap.finale ? " gold" : ""), text: [snap.finale ? "Finale · double points" : null, q.category, q.difficulty].filter(Boolean).join(" · ")}),
      h("h1", {class: "qtext" + (text.length > 150 ? " long" : text.length > 80 ? " mid-length" : ""), text})), fill ? ring : null),
    tiles, h("div", {class: "under"}, h("div", {}, answered, explain), callout), board));
};
setInterval(() => { if (snap && snap.state === "playing" && (!snap.revealed || snap.auto_advance)) paint(); }, 200);

const calls = (box) => {
  const lines = [];
  if (snap.fastest && snap.fastest.name) lines.push("⚡ Fastest: " + snap.fastest.name + " in " + snap.fastest.seconds + "s");
  const hot = snap.players.filter((p) => p.correct && p.streak >= 3).sort((a, b) => b.streak - a.streak)[0];
  if (hot) lines.push("🔥 " + hot.name + " is on a run of " + hot.streak);
  if (snap.players.length > 1 && snap.players.every((p) => p.correct)) lines.push("🎯 Everyone got it");
  else if (snap.players.length > 1 && snap.players.every((p) => !p.correct)) lines.push("😶 Nobody got that one");
  setKids(box, lines.slice(0, 2).map((line) => h("div", {text: line})));
};

const rankBoard = () => {
  const ranked = snap.players.slice().sort((a, b) => b.score - a.score || a.name.localeCompare(b.name));
  const now = {}; ranked.forEach((p, i) => { now[p.name] = i; });
  const rows = ranked.slice(0, 5).map((p, i) => {
    const was = before[p.name], move = was === undefined || was === i ? "" : was > i ? "up" : "down";
    const row = h("div", {class: "rank", style: {animationDelay: (i * 0.07) + "s"}}, h("span", {class: "n", text: String(i + 1)}), h("span", {text: p.name}),
      h("span", {class: "move " + move, text: move === "up" ? "▲" : move === "down" ? "▼" : ""}), h("span", {class: "pts", text: String(p.score)}));
    return row;
  });
  standings = now;
  return h("aside", {class: "board", "aria-label": "Standings"}, h("h2", {text: "Standings"}), rows);
};

// ---- the end ----
const finished = () => {
  before = {}; progress.hidden = true; paint = () => {};
  const places = (snap.podium || []).slice(0, 3);
  const order = [places[1], places[0], places[2]].filter(Boolean);
  const steps = order.map((p) => { const slot = places.indexOf(p) + 1;
    return h("div", {class: "step p" + slot}, h("div", {class: "who", text: p.name}), h("div", {class: "pts", text: p.score + " points"}),
      h("div", {class: "block", text: String(p.place)})); });
  const awards = (snap.awards || []).map((a, i) => h("div", {class: "award", style: {animationDelay: (0.9 + i * 0.25) + "s"}, title: a.why},
    h("b", {text: a.title}), h("span", {text: a.name}), h("small", {text: a.why})));
  note.textContent = "Play again from the phone that made the room";
  show(h("section", {class: "final"}, h("h1", {text: places.length ? places[0].name + " wins!" : "That's the game"}),
    h("div", {class: "podium"}, steps), h("div", {class: "awards"}, awards)));
  confetti(); sfx.finish();
};
// The standings a reveal showed become "before" once the next question is on screen.
setInterval(() => { if (snap && snap.state === "playing" && !snap.revealed && Object.keys(standings).length) { before = standings; standings = {}; } }, 500);

// ---- keys (a TV remote sends arrows and OK) and staying awake ----
document.addEventListener("keydown", (event) => {
  if (event.target instanceof HTMLInputElement) return;
  if (event.key === "s" || event.key === "S") setSound(!soundOn);
  else if (event.key === "Escape" && code) enter("");
});
let wake = null;
const awake = async () => { try { if ("wakeLock" in navigator && !wake) { wake = await navigator.wakeLock.request("screen"); wake.addEventListener("release", () => { wake = null; }); } } catch (_) { /* optional */ } };
document.addEventListener("visibilitychange", () => { if (!document.hidden) awake(); });
awake();

if (code.length >= 4) watch(code); else enter("");
"""
