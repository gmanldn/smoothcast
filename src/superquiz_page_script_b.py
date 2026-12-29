"""SuperQuiz page: script, slice 2 of 3 (#9458). Joined by ``superquiz_page``; split only to keep modules small.

The QR encoder is carried over from the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later).
"""
from __future__ import annotations

PART = r"""    toggle("Sound effects", "Little synth cues for right, wrong and the clock", prefs.sound, (on) => { prefs.sound = on; savePrefs(); if (on) sfx.right(); }),
    toggle("Move on by itself", "Show the next question after a short pause", prefs.autoNext, (on) => { prefs.autoNext = on; savePrefs(); }),
    toggle("Calm mode", "No confetti or motion", prefs.calm, (on) => { prefs.calm = on; savePrefs(); }),
    h("button", {class: "btn wide", type: "button", text: "Change my name", onclick: () => askName(() => { closeSheet(); toast("Hello, " + profile.name + "."); })}),
    h("button", {class: "btn wide", type: "button", text: "Question sources", onclick: sourceSheet}),
    h("button", {class: "btn wide danger", type: "button", text: "Forget my stats and seen questions", onclick: () => {
      ["stats", "seen", "setup"].forEach(store.drop);
      Object.assign(stats, {games: 0, answered: 0, correct: 0, bestStreak: 0, bestScore: 0, dailyDay: "", dailyScore: 0});
      closeSheet(); toast("Fresh start."); home();
    }}),
    h("p", {class: "dim small", text: "SuperQuiz " + VERSION + " · a SmoothCast easter egg"}));
};
document.getElementById("open-settings").addEventListener("click", settingsSheet);
// Under superquiz.local the root is SuperQuiz again, so "Back to SmoothCast" names the house address.
if (/^superquiz\.local\.?$/.test(location.hostname))
  document.getElementById("sc-home").href = "http://smoothcast.local" + (location.port ? ":" + location.port : "") + "/";

// ---- presence: who else has SuperQuiz open on this Wi-Fi ----
const presence = {secret: "", id: "", invites: [], dismissed: []};
try { presence.secret = sessionStorage.getItem("sq2.presence") || ""; } catch (_) { /* no session storage */ }
// A new card signals play once. An unattended tab must not keep fetching.
let lastPlayedCard = null;
const heartbeat = async () => {
  if (!profile.name || document.hidden) return;
  try {
    const card = document.querySelector(".qcard");
    const playing = !!card && card !== lastPlayedCard;
    const reply = await api("POST", "/presence", {playing, name: profile.name, dismiss: presence.dismissed.splice(0)}, {"X-SuperQuiz-Presence": presence.secret});
    lastPlayedCard = card;
    if (reply.secret) { presence.secret = reply.secret; try { sessionStorage.setItem("sq2.presence", reply.secret); } catch (_) { /* fine */ } }
    presence.id = reply.id || presence.id;
    const fresh = (reply.invites || []).filter((i) => !presence.invites.some((old) => old.code === i.code));
    presence.invites = reply.invites || [];
    if (fresh.length) { sfx.join(); buzz(60); document.dispatchEvent(new CustomEvent("sq-invites")); }
  } catch (_) { /* presence is best effort */ }
};
setInterval(heartbeat, 9000);
addEventListener("pagehide", () => {
  if (!presence.secret) return;
  try { fetch(API + "/presence/leave", {method: "POST", keepalive: true, headers: {"Content-Type": "application/json", "X-SuperQuiz-Presence": presence.secret}, body: "{}"}); } catch (_) { /* leaving anyway */ }
});

// ---- home ----
function home() {
  closeSheet();
  if (location.search) history.replaceState(null, "", location.pathname);
  const invites = h("div", {class: "stack"});
  const paintInvites = () => invites.replaceChildren(...presence.invites.map((invite) => h("div", {class: "banner"},
    avatar(invite.host_name), h("div", {class: "grow"}, h("b", {text: invite.host_name + " invited you"}), h("div", {class: "small muted", text: "Room " + invite.code})),
    h("button", {class: "btn small primary", type: "button", text: "Join", onclick: () => needName(() => joinRoom(invite.code))}),
    h("button", {class: "btn small ghost", type: "button", "aria-label": "Dismiss invitation", text: "✕", onclick: () => {
      presence.dismissed.push(invite.code); presence.invites = presence.invites.filter((i) => i.code !== invite.code); paintInvites(); }}))));
  const onInvites = () => paintInvites();
  document.addEventListener("sq-invites", onInvites); onLeave(() => document.removeEventListener("sq-invites", onInvites));
  paintInvites();

  const mode = (emoji, title, copy, go, tone, action) => h("button", {class: "mode", type: "button", style: {"--tone": tone}, onclick: () => { sfx.tap(); action(); }},
    h("span", {class: "emoji", text: emoji}), h("b", {text: title}), h("span", {text: copy}), h("span", {class: "go", text: go + " →"}));
  const today = new Date();
  const dailyNote = h("span", {class: "small muted", text: "The same ten questions for everyone in the house today."});
  const dailyDone = stats.dailyDay === localDay();
  const daily = h("button", {class: "daily", type: "button", onclick: () => { sfx.tap(); needName(startDaily); }},
    h("span", {class: "cal"}, h("small", {text: today.toLocaleDateString("en-GB", {month: "short"}).toUpperCase()}), h("b", {text: String(today.getDate())})),
    h("span", {class: "grow"}, h("b", {style: {display: "block", fontSize: "1.1rem"}, text: "Daily 10"}), dailyNote),
    h("span", {class: "pill" + (dailyDone ? " hot" : ""), text: dailyDone ? "⭐ " + fmt(stats.dailyScore) : "Play"}));
  const accuracy = stats.answered ? Math.round(100 * stats.correct / stats.answered) + "%" : "–";
  const rooms = h("div", {class: "stack"});
  const paintRooms = async () => {
    try {
      const found = (await api("GET", "/rooms")).rooms || [];
      rooms.replaceChildren(...(found.length ? [h("span", {class: "eyebrow", text: "Rooms open on this Wi-Fi"})] : []),
        ...found.map((room) => h("div", {class: "item"}, avatar(room.host_name),
          h("div", {class: "grow"}, h("b", {text: room.host_name + "'s room"}),
            h("div", {class: "small muted", text: room.player_count + " in · " + room.question_count + " questions" + (room.category ? " · " + room.category : "")})),
          h("button", {class: "btn small primary", type: "button", text: "Join", onclick: () => needName(() => joinRoom(room.code))}))));
    } catch (_) { /* the list is optional */ }
  };
  paintRooms(); every(5000, paintRooms);
  loadSources(); every(8000, loadSources);
  heartbeat();

  show(
    h("section", {class: "hero"},
      h("h1", {}, "Super", h("em", {text: "Quiz"}), h("span", {class: "mark", text: "?"})),
      h("p", {text: "Quiz night, wherever SmoothCast is playing. Grab the sofa, pick a mode."})),
    h("div", {class: "stack"},
      h("button", {class: "btn primary wide", type: "button", text: "📺 Cast to TV",
        onclick: () => { sfx.tap(); needName(() => hostSheet("cast")); }}),
      h("a", {class: "btn small ghost", href: "/superquiz/tv", target: "_blank", rel: "noopener noreferrer",
        text: "Show an existing room on this screen"})),
    h("button", {class: "who", type: "button", "aria-label": "Change your name", onclick: () => askName()},
      avatar(profile.name || "?"), h("span", {text: profile.name || "Tell us your name"}), h("span", {class: "dim", text: "✎"})),
    invites,
    h("div", {class: "modes"},
      mode("🎯", "Solo", "You against the clock. Streaks multiply.", "Play now", "var(--accent)", () => setupSheet("solo")),
      mode("🛋️", "Pass & play", "One screen, two to four players, turn by turn.", "Set the table", "var(--warn)", () => setupSheet("table")),
      mode("📡", "Party", "Everyone on this Wi-Fi plays on their own phone.", "Host or join", "var(--blue)", () => needName(() => partyStart()))),
    h("button", {class: "btn wide", type: "button", text: "⚡ Sprint 5 · 10s each · no lifelines",
      onclick: async (event) => {
        const button = event.currentTarget;
        if (button.disabled) return;
        button.disabled = true;
        try {
          const deck = await fetchDeck([], 5, "mixed");
          if (button.isConnected && !window.sqBusy && !layer.firstChild)
            startGame({mode: "sprint", players: [profile.name || "You"], deck, clock: 10, lifelines: false,
              setup: {topics: [], count: 5, level: "mixed"}});
        } catch (error) { toast(error.message); } finally { button.disabled = false; }
      }}),
    daily, rooms,
    h("div", {class: "stats", "aria-label": "Your record on this device"},
      h("div", {class: "stat"}, h("b", {text: fmt(stats.games)}), h("span", {text: "Games"})),
      h("div", {class: "stat"}, h("b", {text: accuracy}), h("span", {text: "Accuracy"})),
      h("div", {class: "stat"}, h("b", {text: "🔥 " + stats.bestStreak}), h("span", {text: "Best streak"})),
      h("div", {class: "stat"}, h("b", {text: fmt(stats.bestScore)}), h("span", {text: "Best score"}))),
    h("p", {class: "foot", text: "SuperQuiz " + VERSION + " · a SmoothCast easter egg"}));
}
const localDay = () => { const d = new Date(); return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0"); };
document.getElementById("brand").addEventListener("click", () => {
  if (window.sqBusy && !confirmLeave()) return;
  if (window.sqLeave) window.sqLeave();
  home();
});
const confirmLeave = () => window.confirm("Leave this game?");
// SuperQuiz for SmoothCast: solo, pass-and-play and the Daily 10.
const LENGTHS = [[5, "Quick 5"], [10, "Classic 10"], [20, "Long 20"], [50, "Marathon 50"], [100, "Solo 100"]];
const LEVELS = [["mixed", "Mixed"], ["easy", "Easy"], ["medium", "Medium"], ["hard", "Hard"], ["challenge", "Curated"]];
const CLOCKS = [[0, "No clock"], [10, "10s"], [15, "15s"], [20, "20s"], [30, "30s"]];
const POINTS = {correct: 100, speed: 50, streakStep: 10, streakMax: 50};
// Several topics per round (#9868): tap to add or remove; none chosen means any topic.
// Headings, a filter and per-heading select-all keep ~40 topics findable on a phone (#9899).
const topicPicker = (saved) => {
  const topics = sources.topics || [], counts = sources.topic_counts || {};
  saved.topics = (saved.topics || [saved.topic]).filter((name) => topics.includes(name));
  delete saved.topic;
  const button = (text, onclick, value) => h("button", {class: "chip", type: "button", "data-value": value, text,
    onclick: () => { sfx.tap(); onclick(); paint(); }});
  const any = button("✨ Any topic", () => { saved.topics = []; });
  const clear = button("Clear", () => { saved.topics = []; });
  const tally = h("small", {class: "dim", role: "status"});
  const grouped = new Set((sources.topic_groups || []).flatMap(([, names]) => names));
  const strays = topics.filter((name) => !grouped.has(name));
  const headings = (sources.topic_groups || []).concat(strays.length ? [["Other", strays]] : []);
  const sections = headings.map(([title, names]) => {
    const chips = names.filter((name) => topics.includes(name)).map((name) => button(
      (TOPIC_EMOJI[name] || "❓") + " " + name + (counts[name] ? " · " + fmt(counts[name]) : ""),
      () => { saved.topics = saved.topics.includes(name) ? saved.topics.filter((t) => t !== name) : saved.topics.concat(name); }, name));
    const shown = () => chips.filter((c) => !c.hidden).map((c) => c.dataset.value);
    const every = () => shown().every((name) => saved.topics.includes(name));
    const all = button("", () => {
      const names = shown(), drop = every();
      saved.topics = saved.topics.filter((t) => !names.includes(t)).concat(drop ? [] : names);
    });
    const summary = h("summary", {});
    const hint = title === "Language practice" ? h("small", {class: "dim",
      text: "Easy · translate into English. Medium · translate from English. Hard · match two words in order."}) : null;
    const fold = h("details", {class: "fold", open: chips.some((c) => saved.topics.includes(c.dataset.value))},
      summary, hint, h("div", {class: "chips", role: "group", "aria-label": title}, all, chips));
    return {title, chips, all, every, summary, fold, shown, wasOpen: null};
  });
  const filter = h("input", {class: "input", type: "search", placeholder: "Find a topic", "aria-label": "Find a topic",
    autocomplete: "off", oninput: () => {
      const wanted = filter.value.trim().toLowerCase();
      sections.forEach((s) => {
        const heading = s.title.toLowerCase().includes(wanted);
        s.chips.forEach((c) => { c.hidden = !(heading || c.dataset.value.toLowerCase().includes(wanted)); });
        if (wanted && s.wasOpen === null) s.wasOpen = s.fold.open;
        s.fold.hidden = !s.shown().length;
        if (wanted) s.fold.open = true;
        else if (s.wasOpen !== null) { s.fold.open = s.wasOpen; s.wasOpen = null; }
      });
      none.hidden = sections.some((s) => !s.fold.hidden);
      paint();
    }, onkeydown: (event) => {
      if (event.key !== "Escape" || !filter.value) return;
      event.preventDefault(); event.stopPropagation(); filter.value = ""; filter.dispatchEvent(new Event("input"));
    }});
  const none = h("small", {class: "dim", text: "No topic matches that."});
  none.hidden = true;
  const paint = () => {
    const picked = saved.topics.length, total = saved.topics.reduce((sum, name) => sum + (counts[name] || 0), 0);
    any.setAttribute("aria-pressed", String(!picked));
    clear.hidden = !picked;
    sections.forEach((s) => {
      s.chips.forEach((c) => c.setAttribute("aria-pressed", String(saved.topics.includes(c.dataset.value))));
      const mine = s.chips.filter((c) => saved.topics.includes(c.dataset.value)).length;
      s.summary.textContent = s.title + " · " + (mine ? mine + " of " + s.chips.length + " picked" : s.chips.length);
      s.all.textContent = (s.every() ? "Unselect " : "Select ") + (filter.value.trim() ? "shown" : "all");
    });
    tally.textContent = picked ? picked + (picked > 1 ? " topics selected, mixed evenly" : " topic selected") +
      (total ? " · " + fmt(total) + " questions" : "") : "Any topic rotates through subject groups. Pick topics to build your own mix.";
  };
  paint();
  return h("div", {class: "field"}, h("span", {text: "Topics"}), h("div", {class: "chips"}, any, clear), tally,
    filter, none, h("div", {}, sections.map((s) => s.fold)));
};
const sourceLabel = (q) => (q.source === "Local" || !q.source ? "SmoothCast deck" : q.source);
const safeLink = (url) => (typeof url === "string" && /^https:\/\/[a-z0-9.-]+\//i.test(url) ? url : "");

function topicBreakdown(log) {
  const topics = new Map();
  for (const entry of log) {
    const name = String(entry.q.category || "").trim() || "General";
    if (!topics.has(name)) topics.set(name, {name, correct: 0, total: 0});
    const row = topics.get(name);
    row.total += 1;
    if (entry.right === true) row.correct += 1;
  }
  return Array.from(topics.values()).sort((a, b) =>
    a.correct * b.total - b.correct * a.total || a.name.localeCompare(b.name));
}

function roundBadges(log, mode) {
  if (mode === "practice") return [];
  const topics = new Set(log.filter((e) => e.right).map((e) => e.q.category).filter(Boolean));
  const awards = [];
  if (topics.size >= 5) awards.push("🌍 All-rounder · " + topics.size + " topics correct");
  if (mode === "sprint" && log.length === 5 && log.every((e) => e.right)) awards.push("⚡ Perfect sprint");
  if (log.length >= 6 && log.slice(-3).every((e) => e.right) && log.slice(0, 3).filter((e) => !e.right).length >= 2)
    awards.push("🔥 Comeback · last three correct");
  return awards;
}

function missedDeck(log) {
  return log.filter((entry) => entry.right !== true).map((entry) => entry.q);
}

function setupSheet(mode) {
  const saved = Object.assign({count: 10, level: "mixed", clock: 20, lifelines: true, names: ["", ""]}, store.get("setup", {}));
  const picker = topicPicker(saved);
  const table = mode === "table";
  if (table && saved.count > 20) saved.count = 10;
  const names = h("div", {class: "stack"});
  const paintNames = () => {
    names.replaceChildren(...saved.names.map((name, index) => h("div", {class: "row"},
      avatar(name || String(index + 1)),
      h("input", {class: "input grow", maxlength: "32", placeholder: "Player " + (index + 1), value: name, "aria-label": "Player " + (index + 1) + " name",
        oninput: (event) => { saved.names[index] = event.target.value; }}),
      saved.names.length > 2 ? h("button", {class: "icon-btn", type: "button", "aria-label": "Remove player " + (index + 1), text: "✕",
        onclick: () => { saved.names.splice(index, 1); paintNames(); }}) : null)),
      saved.names.length < 4 ? h("button", {class: "btn small ghost", type: "button", text: "+ Add a player", onclick: () => { saved.names.push(""); paintNames(); }}) : null);
  };
  if (table) { if (!saved.names[0]) saved.names[0] = profile.name; paintNames(); }
  const go = h("button", {class: "btn primary wide", type: "button", text: table ? "Start the match" : "Start", onclick: async () => {
    const players = table ? saved.names.map((name, i) => cleanName(name) || "Player " + (i + 1)) : [profile.name || "You"];
    if (new Set(players.map((p) => p.toLowerCase())).size !== players.length) { toast("Give each player a different name."); return; }
    store.set("setup", saved);
    go.disabled = true; go.textContent = "Shuffling…";
    try {
      const deck = await fetchDeck(saved.topics, saved.count * players.length, saved.level);
      closeSheet();
      startGame({mode, players, deck, clock: saved.clock, lifelines: saved.lifelines, setup: saved});
    } catch (error) { toast(error.message); go.disabled = false; go.textContent = "Try again"; }
  }});
  sheet(table ? "Pass & play" : "Solo",
    table ? h("div", {class: "field"}, h("span", {text: "Who's playing"}), names) : null,
    picker,
    chipGroup(table ? "Questions each" : "Length", table ? LENGTHS.slice(0, 3) : LENGTHS, saved.count, (value) => { saved.count = Number(value); }),
    chipGroup("Difficulty", LEVELS, saved.level, (value) => { saved.level = value; }),
    chipGroup("Clock", CLOCKS, saved.clock, (value) => { saved.clock = Number(value); }),
    toggle("Lifelines", "One 50:50 and one skip per player", saved.lifelines, (on) => { saved.lifelines = on; }),
    go);
}

async function fetchDeck(topic, count, level) {
  const requested = clamp(count, 1, 100);
  const pick = Array.isArray(topic) ? {categories: topic} : {category: topic || null};
  const reply = await api("POST", "/questions", {count: requested, ...pick, difficulty: level || "mixed",
    exclude_questions: recentSeen(store.get("seen", [])), last_opening: store.get("lastOpening", "")});
  const deck = (reply.questions || []).filter((q) => q && q.question && q.answer);
  if (!deck.length) throw new Error("No questions you have not seen for that mix. Try another topic or difficulty, or forget seen questions.");
  store.set("lastOpening", deck[0].question);
  if (deck.length < requested) toast("Only " + deck.length + " of " + requested + " questions available for this mix. Playing the shorter round.");
  return deck;
}

async function startDaily() {
  try {
    const daily = await api("GET", "/daily");
    startGame({mode: "daily", players: [profile.name], deck: daily.questions, clock: 20, lifelines: false, day: daily.day});
  } catch (error) { toast(error.message); }
}

function startGame(config) {
  const g = {
    mode: config.mode, deck: config.deck, clock: config.clock, lifelinesOn: config.lifelines, day: config.day, setup: config.setup, index: 0,
    players: config.players.map((name) => ({name, score: 0, streak: 0, best: 0, correct: 0, answered: 0, fifty: config.lifelines, skip: config.lifelines})),
    log: [],
  };
  window.sqBusy = true;
  window.sqLeave = () => { stop(); window.sqBusy = false; window.sqLeave = null; };
  const solo = g.players.length === 1;
  const total = g.deck.length;
  let locked = false, deadline = 0, shownAt = 0, timerId = 0, autoId = 0, lastTick = 0;
  const stop = () => { clearInterval(timerId); clearTimeout(autoId); timerId = autoId = 0; };

  const question = () => {
    stop(); locked = false;
    const q = g.deck[g.index], player = g.players[g.index % g.players.length];
    const wrong = shuffle((q.incorrect_answers || []).filter((x) => String(x).trim())).slice(0, 3);
    const options = shuffle([q.answer].concat(wrong));
    const bar = h("i", {style: {width: (100 * g.index / total) + "%"}});
    const scorePill = h("span", {class: "pill", text: "⭐ " + fmt(player.score)});
    const streakPill = h("span", {class: "pill" + (player.streak >= 3 ? " hot" : ""), text: "🔥 " + player.streak});
    const ringText = h("b", {text: g.clock ? String(g.clock) : ""});
    const NS = "http://www.w3.org/2000/svg";
    const ring = h("div", {class: "ring", "aria-hidden": "true"});
    if (g.clock) {
      const svg = document.createElementNS(NS, "svg"); svg.setAttribute("viewBox", "0 0 60 60");
      const track = document.createElementNS(NS, "circle"), fill = document.createElementNS(NS, "circle");
      for (const c of [track, fill]) { c.setAttribute("cx", "30"); c.setAttribute("cy", "30"); c.setAttribute("r", "26"); }
      track.setAttribute("class", "track"); fill.setAttribute("class", "fill");
      fill.setAttribute("stroke-dasharray", "163.4"); fill.setAttribute("stroke-dashoffset", "0");
      svg.append(track, fill); ring.append(svg, ringText); ring.fillEl = fill;
    }
    const answers = h("div", {class: "answers" + (options.every((o) => String(o).length <= 28) ? " grid" : ""), role: "group", "aria-label": "Answers"});
    const feedback = h("div", {});
    const lifelines = h("div", {class: "lifelines"});
    const next = h("button", {class: "btn primary", type: "button", hidden: true,
      text: g.index + 1 >= total ? "See results" : "Next question", onclick: () => advance()});
    const buttons = options.map((text, i) => h("button", {class: "ans", type: "button", "data-answer": text, onclick: () => choose(text)},
      h("span", {class: "key", text: "ABCD"[i] || "•"}), h("span", {text})));
    answers.append(...buttons);
    const recall = g.mode === "practice" ? h("button", {class: "btn wide", type: "button",
      text: "Think of the answer, then show choices", onclick: () => {
        recall.hidden = true; answers.hidden = false; buttons[0].focus();
      }}) : null;
    if (recall) answers.hidden = true;

    const finish = (picked, timedOut) => {
      if (locked) return; locked = true; stop();
      const right = picked !== null && picked === q.answer;
      const seconds = (performance.now() - shownAt) / 1000;
      let gained = 0;
      player.answered += 1;
      if (right) {
        player.streak += 1; player.best = Math.max(player.best, player.streak); player.correct += 1;
        gained = POINTS.correct + (g.clock ? Math.round(POINTS.speed * clamp(1 - seconds / g.clock, 0, 1)) : 0)
          + Math.min(POINTS.streakMax, POINTS.streakStep * (player.streak - 1));
        player.score += gained;
      } else { player.streak = 0; }
      g.log.push({q, picked, right, gained, player: player.name});
      for (const button of buttons) {
        button.disabled = true;
        if (button.dataset.answer === q.answer) button.classList.add("right");
        else if (button.dataset.answer === picked) button.classList.add("wrong");
      }
      lifelines.hidden = true;
      if (right) { sfx.right(); buzz(30); if (player.streak && player.streak % 5 === 0) confetti(60); } else { sfx.wrong(); buzz([40, 60, 40]); }
      scorePill.textContent = "⭐ " + fmt(player.score); scorePill.classList.add("pop");
      streakPill.textContent = "🔥 " + player.streak; streakPill.classList.toggle("hot", player.streak >= 3);
      const link = safeLink(q.source_url);
      feedback.replaceChildren(h("div", {class: "fb " + (right ? "good" : "poor")},
        right ? h("span", {class: "pts", text: "+" + gained}) : null,
        h("b", {text: right ? (player.streak >= 3 ? player.streak + " in a row!" : "Correct!") : timedOut ? "Time's up." : "Not quite."}),
        right ? null : h("span", {text: "It was " + q.answer + "."}),
        q.explanation ? h("p", {class: "muted small", text: q.explanation}) : null,
        link ? h("a", {class: "small", href: link, target: "_blank", rel: "noopener noreferrer", text: "Read more at " + sourceLabel(q) + " ↗"}) : null));
      announce(right ? "Correct. Plus " + gained + " points." : "Not correct. The answer was " + q.answer + ".");
      next.hidden = false; next.focus({preventScroll: true});
      if (prefs.autoNext) autoId = setTimeout(advance, q.explanation ? 5200 : right ? 1900 : 3200);
    };
    const choose = (text) => { if (!locked) { sfx.tap(); finish(text, false); } };

    if (g.lifelinesOn) {
      const fifty = h("button", {class: "life", type: "button", disabled: !player.fifty || options.length < 4, text: "✂️ 50:50", onclick: () => {
        if (locked || !player.fifty) return;
        player.fifty = false; fifty.disabled = true; sfx.tap();
        shuffle(buttons.filter((b) => b.dataset.answer !== q.answer)).slice(0, 2).forEach((b) => { b.disabled = true; b.classList.add("gone"); });
      }});
      const skip = h("button", {class: "life", type: "button", disabled: !player.skip, text: "⏭️ Skip", onclick: () => {
        if (locked || !player.skip) return;
        player.skip = false; locked = true; stop(); sfx.tap();
        g.log.push({q, picked: null, right: false, gained: 0, player: player.name, skipped: true});
        advance();
      }});
      lifelines.append(fifty, skip);
    }

    show(
      h("div", {class: "hud"}, h("div", {class: "bar", role: "progressbar", "aria-valuemin": "0", "aria-valuemax": String(total), "aria-valuenow": String(g.index),
        "aria-label": "Question " + (g.index + 1) + " of " + total}, bar), h("span", {class: "pill", text: (g.index + 1) + " / " + total})),
      solo ? h("div", {class: "row"}, g.mode === "daily" ? h("span", {class: "badge", text: "📅 Daily 10"}) : null, h("span", {class: "grow"}), scorePill, streakPill)
        : [h("div", {class: "scores"}, g.players.map((p) => h("div", {class: "score-chip" + (p === player ? " me" : "")}, avatar(p.name), h("span", {text: p.name}), h("b", {text: fmt(p.score)})))),
           h("div", {class: "turn"}, avatar(player.name), h("span", {text: player.name + ", you're up"}), h("span", {class: "grow"}), streakPill)],
      h("article", {class: "qcard"},
        g.clock ? ring : null,
        h("div", {class: "qmeta"}, h("span", {class: "tag", text: (TOPIC_EMOJI[q.category] || "") + " " + (q.category || "General")}),
          h("span", {class: "tag " + (q.difficulty || "medium"), text: q.difficulty || "medium"}), h("span", {class: "tag src", text: sourceLabel(q)})),
        h("h2", {class: "qtext", tabindex: "-1", text: q.question})),
      recall, answers, feedback, lifelines,
      h("div", {class: "actions"}, h("button", {class: "btn ghost", type: "button", text: "Quit", onclick: () => { if (confirmLeave()) { window.sqLeave(); home(); } }}), next));
    onLeave(stop);
    requestAnimationFrame(() => { bar.style.width = (100 * (g.index + 1) / total) + "%"; });
    let heading = view.querySelector(".qtext");
    if (heading && isVisualRound(q)) {
      const clue = quizClue({...q, options: answers.hidden ? [] : options}, false);
      heading.replaceWith(clue);
      heading = clue;
    }
    if (heading) heading.focus({preventScroll: true});
    // Record what was actually displayed, even if the player quits or reloads.
    if (g.mode !== "practice" && g.mode !== "daily") rememberSeen([q]);
    shownAt = performance.now();
    if (g.clock) {
      deadline = shownAt + g.clock * 1000; lastTick = g.clock + 1;
      timerId = setInterval(() => {
        const left = Math.max(0, deadline - performance.now()), whole = Math.ceil(left / 1000);
        ring.fillEl.setAttribute("stroke-dashoffset", String(163.4 * (1 - left / (g.clock * 1000))));
        ringText.textContent = String(whole);
        ring.classList.toggle("low", whole <= 5);
        if (whole <= 5 && whole < lastTick && whole > 0) sfx.tick();
        lastTick = whole;
        if (left <= 0) finish(null, true);
      }, 100);
    }
    const keys = (event) => {
      if (layer.firstChild || event.metaKey || event.ctrlKey || event.altKey) return;
      const key = event.key.toLowerCase();
      const slot = "1234".indexOf(key) >= 0 ? "1234".indexOf(key) : "abcd".indexOf(key);
      if (!locked && !answers.hidden && slot >= 0 && buttons[slot] && !buttons[slot].disabled) { event.preventDefault(); choose(buttons[slot].dataset.answer); }
      else if (locked && (key === "enter" || key === " " || key === "arrowright") && document.activeElement.tagName !== "A") { event.preventDefault(); advance(); }
    };
    document.addEventListener("keydown", keys); onLeave(() => document.removeEventListener("keydown", keys));
  };

  const advance = () => {
    stop();
    g.index += 1;
    if (g.index >= total) results(); else question();
  };

  const results = () => {
    window.sqBusy = false; window.sqLeave = null;
    if (g.mode === "daily") rememberSeen(g.deck);
    const me = g.players[0];
    const answered = g.players.reduce((n, p) => n + p.answered, 0), correct = g.players.reduce((n, p) => n + p.correct, 0);
    const bestBefore = stats.bestScore;
    if (g.mode !== "practice") {
      stats.games += 1; stats.answered += answered; stats.correct += correct;
      stats.bestStreak = Math.max(stats.bestStreak, ...g.players.map((p) => p.best));
      if (solo) stats.bestScore = Math.max(stats.bestScore, me.score);
    }
    const ranked = g.players.slice().sort((a, b) => b.score - a.score);
    const share = solo ? "SuperQuiz " + (g.mode === "daily" ? "Daily 10 " : g.mode === "practice" ? "Practice " : "") + me.correct + "/" + total + " · " + fmt(me.score) + " pts · 🔥" + me.best
      : "SuperQuiz: " + ranked.map((p, i) => (i + 1) + ". " + p.name + " " + fmt(p.score)).join(", ");
    const board = h("div", {class: "list"});
    if (g.mode === "daily") {
      if (stats.dailyDay !== g.day || me.score > stats.dailyScore) { stats.dailyDay = g.day; stats.dailyScore = me.score; }
      api("POST", "/daily", {name: me.name, score: me.score, correct: me.correct}).then((reply) => {
        board.replaceChildren(h("span", {class: "eyebrow", text: "Today in this house"}), ...(reply.scores || []).slice(0, 10).map((entry, i) =>
          h("div", {class: "item"}, h("span", {class: "rank", text: String(i + 1)}), avatar(entry.name), h("span", {class: "grow", text: entry.name}),
            h("span", {class: "small muted", text: entry.correct + "/10"}), h("span", {class: "val", text: fmt(entry.score)}))));
      }).catch(() => { board.replaceChildren(h("p", {class: "muted small", text: "Couldn't post to the house board just now."})); });
    }
    if (g.mode !== "practice") store.set("stats", stats);
    const great = solo ? me.correct / total >= 0.7 : true;
    if (great) { sfx.win(); confetti(solo ? 120 : 160); }
    const topics = solo ? h("details", {class: "fold", open: true},
      h("summary", {text: "Topic performance"}),
      h("div", {class: "list"}, topicBreakdown(g.log).map((row) =>
        h("div", {class: "item"}, h("span", {class: "grow", text: row.name}),
          h("span", {class: "small muted", text: row.correct + "/" + row.total + " correct"}),
          h("span", {class: "val", text: Math.round(100 * row.correct / row.total) + "%"}))))) : null;
    const review = h("details", {class: "fold"}, h("summary", {text: "Review the answers"}), h("div", {class: "list"}, g.log.map((entry, i) => {
      const link = safeLink(entry.q.source_url);
      return h("div", {class: "review " + (entry.right ? "good" : "poor")}, h("p", {text: (i + 1) + ". " + entry.q.question}),
        h("small", {text: (solo ? "" : entry.player + ": ") + (entry.skipped ? "skipped" : entry.picked === null ? "no answer" : entry.picked) + (entry.right ? " ✓" : " ✗ · answer: " + entry.q.answer)}),
        entry.q.explanation ? h("p", {class: "muted small", text: entry.q.explanation}) : null,
        link ? h("a", {class: "small", href: link, target: "_blank", rel: "noopener noreferrer", text: sourceLabel(entry.q) + " ↗"}) : h("small", {class: "dim", text: sourceLabel(entry.q)}));
    })));
    const practice = (deck) => startGame({mode: "practice", players: [me.name], deck: shuffle(deck.slice()), clock: 0, lifelines: false});
    const missed = solo ? missedDeck(g.log) : [];
    const again = () => {
      if (g.mode === "practice") { practice(g.deck); return; }
      if (g.mode === "daily") { home(); return; }
      const saved = g.setup || {};
      fetchDeck(saved.topics || saved.topic || "", (saved.count || 10) * g.players.length, saved.level || "mixed")
        .then((deck) => startGame({mode: g.mode, players: g.players.map((p) => p.name), deck, clock: g.clock, lifelines: g.lifelinesOn, setup: saved}))
        .catch((error) => toast(error.message));
    };
    show(
      solo ? h("section", {class: "card result stack"},
          h("span", {class: "eyebrow", text: g.mode === "daily" ? "Daily 10 complete" : g.mode === "practice" ? "Practice complete" : me.correct === total ? "Flawless" : me.correct / total >= 0.7 ? "Nicely done" : "Good effort"}),
          h("div", {class: "big", text: fmt(me.score)}),
          roundBadges(g.log, g.mode).map((text) => h("span", {class: "badge", text})),
          h("p", {class: "muted", text: me.correct + " of " + total + " correct · best streak " + me.best}),
          solo && g.mode !== "daily" && g.mode !== "practice" && me.score > bestBefore && bestBefore > 0 ? h("div", {}, h("span", {class: "badge", text: "🏆 New personal best"})) : null)
        : h("section", {class: "card stack"}, h("span", {class: "eyebrow", text: "Final scores"}), podium(ranked.map((p) => ({name: p.name, score: p.score}))),
          h("div", {class: "list"}, ranked.map((p, i) => h("div", {class: "item"}, h("span", {class: "rank", text: String(i + 1)}), avatar(p.name), h("span", {class: "grow", text: p.name}),
            h("span", {class: "small muted", text: p.correct + " right · 🔥" + p.best}), h("span", {class: "val", text: fmt(p.score)}))))),
      board, topics, review,
      g.mode === "practice" ? h("p", {class: "muted small", text: "Practice does not count towards your stats or the daily leaderboard."}) : null,
      h("div", {class: "actions"},
        h("button", {class: "btn", type: "button", text: "Home", onclick: home}),
        h("button", {class: "btn", type: "button", text: "Share", onclick: () => copyText(share, "Result copied.")}),
        missed.length ? h("button", {class: "btn", type: "button", text: "Retry missed (" + missed.length + ")", onclick: () => practice(missed)}) : null,
        h("button", {class: "btn primary", type: "button", text: g.mode === "daily" ? "Done" : g.mode === "practice" ? "Replay practice" : g.mode === "sprint" ? "Sprint again" : "Play again", onclick: again})));
    announce(solo ? "Finished. " + me.correct + " of " + total + " correct, " + me.score + " points." : "Finished. " + ranked[0].name + " wins.");
  };

  question();
}

function podium(ranked) {
  const order = [ranked[1], ranked[0], ranked[2]], cls = ["p2", "p1", "p3"], medal = ["2", "1", "3"];
  return h("div", {class: "podium"}, order.map((p, i) => p ? h("div", {class: "step " + cls[i]}, avatar(p.name), h("span", {class: "name", text: p.name}),
    h("span", {class: "small muted", text: fmt(p.score)}), h("div", {class: "block", style: {animationDelay: (0.15 * (2 - Math.abs(1 - i) * 1)) + "s"}, text: medal[i]})) : null));
}

async function copyText(text, done) {
  try { await navigator.clipboard.writeText(text); toast(done); }
  catch (_) {
    const area = h("textarea", {style: {position: "fixed", opacity: "0"}}); area.value = text; document.body.append(area); area.select();
    let ok = false; try { ok = document.execCommand("copy"); } catch (_e) { ok = false; }
    area.remove(); toast(ok ? done : "Copy it by hand: " + text);
  }
}
// SuperQuiz for SmoothCast: Party mode. Everyone on this Wi-Fi, each on their own device.
const PARTY_LENGTHS = [[5, "5"], [10, "10"], [15, "15"], [20, "20"], [30, "30"]];
const PARTY_CLOCKS = [[0, "No clock"], [10, "10s"], [15, "15s"], [20, "20s"], [30, "30s"]];
const READ_TIMES = [[3, "Quick"], [5, "Comfortable"], [8, "Relaxed"]];
const STYLES = [["multiple_choice", "Multiple choice"], ["true_false", "True or false"], ["short_answer", "Type it in"],
  ["duel", "Two-choice duel"], ["anagram", "Unscramble"], ["missing_letters", "Missing letters"]];
let party = null;   // {code, playerId, hostToken}

function partyStart(prefill) {
  closeSheet();
  const code = h("input", {class: "input code", maxlength: "6", autocomplete: "off", autocapitalize: "characters", spellcheck: "false", placeholder: "ABC123",
    value: prefill || "", "aria-label": "Room code"});
  const join = () => { const value = code.value.replace(/[^a-z0-9]/gi, "").toUpperCase(); if (value.length < 4) { code.focus(); toast("Type the room code from the host's screen."); return; } joinRoom(value); };
  code.addEventListener("keydown", (event) => { if (event.key === "Enter") join(); });
  const rooms = h("div", {class: "list"});
  const paintRooms = async () => {
    try {
      const found = (await api("GET", "/rooms")).rooms || [];
      rooms.replaceChildren(...found.map((room) => h("div", {class: "item"}, avatar(room.host_name),
        h("div", {class: "grow"}, h("b", {text: room.host_name + "'s room"}), h("div", {class: "small muted", text: room.player_count + " in · " + room.question_count + " questions"})),
        h("button", {class: "btn small primary", type: "button", text: "Join", onclick: () => joinRoom(room.code)}))));
    } catch (_) { /* optional */ }
  };
  show(
    h("section", {class: "stack"}, h("span", {class: "eyebrow", text: "Party mode"}),
      h("h1", {style: {fontSize: "2rem", letterSpacing: "-.03em"}, text: "Everyone plays on their own phone"}),
      h("p", {class: "muted", text: "One person hosts. Everyone else on the same Wi-Fi joins with a code, a link or a QR scan. No accounts."})),
    h("section", {class: "card stack"}, h("h2", {text: "Host a room"}), h("p", {class: "muted small", text: "Pick the round, then share the code."}),
      h("button", {class: "btn primary wide", type: "button", text: "Set up a room", onclick: hostSheet})),
    h("section", {class: "card stack"}, h("h2", {text: "Join a room"}), code,
      h("button", {class: "btn wide", type: "button", text: "Join", onclick: join}), rooms),
    h("div", {class: "actions"}, h("button", {class: "btn ghost", type: "button", text: "← Home", onclick: home})));
  paintRooms(); every(4000, paintRooms); heartbeat();"""
