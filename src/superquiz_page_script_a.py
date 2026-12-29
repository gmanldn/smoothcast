"""SuperQuiz page: script, slice 1 of 3 (#9458). Joined by ``superquiz_page``; split only to keep modules small.

The QR encoder is carried over from the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later).
"""
from __future__ import annotations

import superquiz_clues

PART = r"""// Dependency-free QR encoder (byte mode, versions 1-10, ECC L or M) after the public QR Code Model 2 spec.
// Carried over unchanged from the original SuperQuiz page.
const superquizQr = (text, level, forcedMask) => {
  const ECC = {L: {fmt: 1, per: [7, 10, 15, 20, 26, 18, 20, 24, 30, 18], blocks: [1, 1, 1, 1, 1, 2, 2, 2, 2, 4]},
               M: {fmt: 0, per: [10, 16, 26, 18, 24, 16, 18, 22, 22, 26], blocks: [1, 1, 1, 2, 2, 4, 4, 4, 5, 5]}}[level || "M"];
  const bytes = Array.from(new TextEncoder().encode(String(text)));
  const rawModules = (v) => {
    let r = (16 * v + 128) * v + 64;
    if (v >= 2) { const n = Math.floor(v / 7) + 2; r -= (25 * n - 10) * n - 55; if (v >= 7) r -= 36; }
    return r;
  };
  const dataCapacity = (v) => Math.floor(rawModules(v) / 8) - ECC.per[v - 1] * ECC.blocks[v - 1];
  let version = 0;
  for (let v = 1; v <= 10; v++) {
    const countBits = v < 10 ? 8 : 16;
    if (4 + countBits + 8 * bytes.length <= dataCapacity(v) * 8) { version = v; break; }
  }
  if (!version) return null;
  const size = version * 4 + 17;
  // 1. Data bits -> codewords.
  const bits = [];
  const put = (value, count) => { for (let i = count - 1; i >= 0; i--) bits.push((value >>> i) & 1); };
  put(4, 4); put(bytes.length, version < 10 ? 8 : 16); bytes.forEach((b) => put(b, 8));
  const capBits = dataCapacity(version) * 8;
  put(0, Math.min(4, capBits - bits.length));
  while (bits.length % 8) bits.push(0);
  for (let pad = 0xEC; bits.length < capBits; pad ^= 0xEC ^ 0x11) put(pad, 8);
  const data = [];
  for (let i = 0; i < bits.length; i += 8) { let b = 0; for (let j = 0; j < 8; j++) b = (b << 1) | bits[i + j]; data.push(b); }
  // 2. Reed-Solomon error correction per block, then interleave.
  const gfMul = (x, y) => { let z = 0; for (let i = 7; i >= 0; i--) { z = (z << 1) ^ ((z >>> 7) * 0x11D); z ^= ((y >>> i) & 1) * x; } return z; };
  const divisor = (degree) => {
    const result = new Array(degree).fill(0); result[degree - 1] = 1;
    let root = 1;
    for (let i = 0; i < degree; i++) {
      for (let j = 0; j < result.length; j++) { result[j] = gfMul(result[j], root); if (j + 1 < result.length) result[j] ^= result[j + 1]; }
      root = gfMul(root, 0x02);
    }
    return result;
  };
  const remainder = (block, div) => {
    const result = div.map(() => 0);
    block.forEach((b) => { const factor = b ^ result.shift(); result.push(0); div.forEach((coef, i) => { result[i] ^= gfMul(coef, factor); }); });
    return result;
  };
  const numBlocks = ECC.blocks[version - 1], eccLen = ECC.per[version - 1];
  const rawCodewords = Math.floor(rawModules(version) / 8);
  const numShort = numBlocks - (rawCodewords % numBlocks), shortLen = Math.floor(rawCodewords / numBlocks);
  const blocks = [], div = divisor(eccLen);
  for (let i = 0, k = 0; i < numBlocks; i++) {
    const len = shortLen - eccLen + (i < numShort ? 0 : 1);
    const chunk = data.slice(k, k + len); k += len;
    const ecc = remainder(chunk, div);
    if (i < numShort) chunk.push(0);
    blocks.push(chunk.concat(ecc));
  }
  const all = [];
  for (let i = 0; i < blocks[0].length; i++) blocks.forEach((block, j) => { if (i !== shortLen - eccLen || j >= numShort) all.push(block[i]); });
  // 3. Function patterns.
  const modules = Array.from({length: size}, () => new Array(size).fill(false));
  const isFn = Array.from({length: size}, () => new Array(size).fill(false));
  const setFn = (x, y, dark) => { modules[y][x] = dark; isFn[y][x] = true; };
  for (let i = 0; i < size; i++) { setFn(6, i, i % 2 === 0); setFn(i, 6, i % 2 === 0); }
  const finder = (cx, cy) => {
    for (let dy = -4; dy <= 4; dy++) for (let dx = -4; dx <= 4; dx++) {
      const dist = Math.max(Math.abs(dx), Math.abs(dy)), x = cx + dx, y = cy + dy;
      if (x >= 0 && x < size && y >= 0 && y < size) setFn(x, y, dist !== 2 && dist !== 4);
    }
  };
  finder(3, 3); finder(size - 4, 3); finder(3, size - 4);
  const numAlign = version === 1 ? 0 : Math.floor(version / 7) + 2;
  if (numAlign) {
    const step = Math.ceil((version * 4 + 4) / (numAlign * 2 - 2)) * 2;
    const pos = [6];
    for (let p = size - 7; pos.length < numAlign; p -= step) pos.splice(1, 0, p);
    pos.forEach((cx, i) => pos.forEach((cy, j) => {
      if ((i === 0 && j === 0) || (i === 0 && j === numAlign - 1) || (i === numAlign - 1 && j === 0)) return;
      for (let dy = -2; dy <= 2; dy++) for (let dx = -2; dx <= 2; dx++) setFn(cx + dx, cy + dy, Math.max(Math.abs(dx), Math.abs(dy)) !== 1);
    }));
  }
  const drawFormat = (mask) => {
    const d = (ECC.fmt << 3) | mask; let rem = d;
    for (let i = 0; i < 10; i++) rem = (rem << 1) ^ ((rem >>> 9) * 0x537);
    const fb = ((d << 10) | rem) ^ 0x5412, bit = (i) => ((fb >>> i) & 1) !== 0;
    for (let i = 0; i <= 5; i++) setFn(8, i, bit(i));
    setFn(8, 7, bit(6)); setFn(8, 8, bit(7)); setFn(7, 8, bit(8));
    for (let i = 9; i < 15; i++) setFn(14 - i, 8, bit(i));
    for (let i = 0; i < 8; i++) setFn(size - 1 - i, 8, bit(i));
    for (let i = 8; i < 15; i++) setFn(8, size - 15 + i, bit(i));
    setFn(8, size - 8, true);
  };
  drawFormat(0);
  if (version >= 7) {
    let rem = version;
    for (let i = 0; i < 12; i++) rem = (rem << 1) ^ ((rem >>> 11) * 0x1F25);
    const vb = (version << 12) | rem;
    for (let i = 0; i < 18; i++) {
      const dark = ((vb >>> i) & 1) !== 0, a = size - 11 + (i % 3), b = Math.floor(i / 3);
      setFn(a, b, dark); setFn(b, a, dark);
    }
  }
  // 4. Zigzag data placement.
  let idx = 0;
  for (let right = size - 1; right >= 1; right -= 2) {
    if (right === 6) right = 5;
    for (let vert = 0; vert < size; vert++) for (let j = 0; j < 2; j++) {
      const x = right - j, upward = ((right + 1) & 2) === 0, y = upward ? size - 1 - vert : vert;
      if (!isFn[y][x] && idx < all.length * 8) { modules[y][x] = ((all[idx >>> 3] >>> (7 - (idx & 7))) & 1) !== 0; idx++; }
    }
  }
  // 5. Mask selection by penalty score (or forced for verification).
  const applyMask = (mask) => {
    for (let y = 0; y < size; y++) for (let x = 0; x < size; x++) {
      const inv = [(x + y) % 2 === 0, y % 2 === 0, x % 3 === 0, (x + y) % 3 === 0, (Math.floor(x / 3) + Math.floor(y / 2)) % 2 === 0,
                   x * y % 2 + x * y % 3 === 0, (x * y % 2 + x * y % 3) % 2 === 0, ((x + y) % 2 + x * y % 3) % 2 === 0][mask];
      if (!isFn[y][x] && inv) modules[y][x] = !modules[y][x];
    }
  };
  const penalty = () => {
    let result = 0;
    const runs = (line) => {
      let score = 0, run = 1;
      for (let i = 1; i < line.length; i++) { if (line[i] === line[i - 1]) { run++; if (run === 5) score += 3; else if (run > 5) score++; } else run = 1; }
      return score;
    };
    const finderLike = (line) => {
      let score = 0; const pat = [1, 0, 1, 1, 1, 0, 1];
      for (let i = 0; i + 7 <= line.length; i++) {
        if (pat.every((v, k) => (line[i + k] ? 1 : 0) === v)) {
          const before = Array.from({length: Math.min(4, i)}, (_, k) => line[i - 1 - k]).every((v) => !v);
          const after = i + 7 + 4 <= line.length && [0, 1, 2, 3].every((k) => !line[i + 7 + k]);
          if (before) score += 40; if (after) score += 40;
        }
      }
      return score;
    };
    for (let y = 0; y < size; y++) { result += runs(modules[y]) + finderLike(modules[y]); }
    for (let x = 0; x < size; x++) { const col = modules.map((row) => row[x]); result += runs(col) + finderLike(col); }
    for (let y = 0; y < size - 1; y++) for (let x = 0; x < size - 1; x++) { const c = modules[y][x]; if (c === modules[y][x + 1] && c === modules[y + 1][x] && c === modules[y + 1][x + 1]) result += 3; }
    const dark = modules.reduce((sum, row) => sum + row.filter(Boolean).length, 0), total = size * size;
    result += (Math.ceil(Math.abs(dark * 20 - total * 10) / total) - 1) * 10;
    return result;
  };
  let mask = forcedMask;
  if (typeof mask !== "number" || mask < 0) {
    let best = Infinity;
    for (let m = 0; m < 8; m++) { applyMask(m); drawFormat(m); const p = penalty(); if (p < best) { best = p; mask = m; } applyMask(m); }
  }
  applyMask(mask); drawFormat(mask);
  return {size, version, mask, modules};
};
const qrSvg = (text) => {
  const qr = superquizQr(text, "M");
  if (!qr) return null;
  const quiet = 4, dim = qr.size + quiet * 2;
  let path = "";
  qr.modules.forEach((row, y) => row.forEach((dark, x) => { if (dark) path += "M" + (x + quiet) + " " + (y + quiet) + "h1v1h-1z"; }));
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(NS, "svg");
  svg.setAttribute("viewBox", "0 0 " + dim + " " + dim);
  svg.setAttribute("shape-rendering", "crispEdges");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", "QR code for the join link");
  const bg = document.createElementNS(NS, "rect");
  bg.setAttribute("width", "100%"); bg.setAttribute("height", "100%"); bg.setAttribute("fill", "#fff");
  const ink = document.createElementNS(NS, "path");
  ink.setAttribute("d", path); ink.setAttribute("fill", "#102128");
  svg.append(bg, ink);
  return svg;
};
"use strict";
""" + superquiz_clues.SCRIPT + r"""
// SuperQuiz for SmoothCast: shared pieces (helpers, storage, sound, confetti, sources, home, settings).
const VERSION = "__VERSION__";
const API = "/superquiz/api";
const view = document.getElementById("view");
const layer = document.getElementById("layer");
const TONES = ["#32CFDB", "#42A6FF", "#F5C451", "#7EE0A2", "#FFB4A9", "#BEC9D3"];
const TOPIC_EMOJI = {"General Knowledge": "🧠", "Science": "🔬", "History": "🏛️", "Geography": "🌍", "Literature": "📚",
  "Link Three": "🧷", "Time Shuffle": "⏳", "Turn Tracker": "🧭",
  "Mathematics": "➗", "Technology": "💻", "Art": "🎨", "Sports": "⚽", "Music": "🎵", "Food": "🍜", "Film & TV": "🎬",
  "Games": "🎮", "Animals": "🐾", "Mythology": "⚡", "Society": "🏙️", "Space & Astronomy": "🪐", "Engineering": "⚙️",
  "Everyday Skills": "🧰", "World Flavours": "🥘",
  "Physics": "⚛️", "Chemistry": "🧪", "Biology": "🧬", "Medicine & Anatomy": "🩺", "Computing": "🖥️", "British History": "👑",
  "World History": "📜", "Classical Music": "🎻", "Nature": "🌿", "Philosophy": "🤔", "Economics": "📈", "Architecture": "📐",
  "Word Meanings": "📖",
  "AI": "🤖", "Languages": "🗣️", "Film": "🎞️", "Television": "📺", "Football": "🥅", "Motor Sport": "🏎️", "Transport": "🚆",
  "Chemical Elements": "⚗️", "World Capitals": "🚩", "Puzzle Ladder": "🪜", "World Traditions": "🌏",
  "Double Meanings": "🎭", "Missing Links": "🔗", "What Connects?": "🧩",
  "French": "🇫🇷", "Spanish": "🇪🇸", "Italian": "🇮🇹", "Portuguese": "🇵🇹", "German": "🇩🇪",
  "Dutch": "🇳🇱", "Polish": "🇵🇱", "Turkish": "🇹🇷", "Swahili": "🇹🇿", "Indonesian": "🇮🇩",
  "Japanese": "🇯🇵", "Mandarin": "🇨🇳", "Korean": "🇰🇷", "Hindi": "🇮🇳", "Arabic": "🪶", "Greek": "🇬🇷"};

const h = (tag, props, ...kids) => {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") el.className = value;
    else if (key === "text") el.textContent = value;
    else if (key === "style") Object.assign(el.style, value);
    else if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "value") el.value = value;
    else el.setAttribute(key, value === true ? "" : String(value));
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
};
const fmt = (n) => Number(n || 0).toLocaleString("en-GB");
const clamp = (n, lo, hi) => Math.max(lo, Math.min(hi, n));
const shuffle = (list) => {
  const a = list.slice();
  for (let i = a.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [a[i], a[j]] = [a[j], a[i]];
  }
  return a;
};
const cleanName = (value) => String(value || "").replace(/\s+/g, " ").trim().slice(0, 32);
const toneFor = (name) => {
  let sum = 0;
  for (const ch of String(name || "?")) sum = (sum * 31 + ch.codePointAt(0)) >>> 0;
  return TONES[sum % TONES.length];
};
const avatar = (name) => h("span", {class: "avatar", style: {background: toneFor(name)}, "aria-hidden": "true",
  text: (Array.from(String(name || "?").trim())[0] || "?").toUpperCase()});
const announce = (text) => { const el = document.getElementById("announce"); el.textContent = ""; setTimeout(() => { el.textContent = text; }, 30); };

// ---- storage: every read and write may fail (private mode, full disk) ----
const store = {
  get(key, fallback) {
    try { const raw = localStorage.getItem("sq2." + key); return raw === null ? fallback : JSON.parse(raw); } catch (_) { return fallback; }
  },
  set(key, value) { try { localStorage.setItem("sq2." + key, JSON.stringify(value)); } catch (_) { /* keep playing */ } },
  drop(key) { try { localStorage.removeItem("sq2." + key); } catch (_) { /* nothing to drop */ } },
};
const prefs = Object.assign({sound: true, calm: false, autoNext: true}, store.get("prefs", {}));
const savePrefs = () => { store.set("prefs", prefs); document.body.classList.toggle("calm", !!prefs.calm); };
const profile = Object.assign({name: ""}, store.get("profile", {}));
const stats = Object.assign({games: 0, answered: 0, correct: 0, bestStreak: 0, bestScore: 0, dailyDay: "", dailyScore: 0}, store.get("stats", {}));
const calm = () => prefs.calm || (window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
const SEEN_CAP = 4000;  // full signatures: daily, generated and older history
const SEEN_ID_CAP = 20000;  // short server ids: more than the catalogue plus a full bank
const SEEN_BYTES = 640 * 1024;  // headroom under the server's 768 KiB body cap
const sigOf = (q) => q.sid || [q.question, q.answer, q.category || "General"].map((s) => String(s).trim().toLowerCase()).join("\u241f");
function recentSeen(previous, questions = []) {
  const entries = (Array.isArray(previous) ? previous : []).concat(questions.map(sigOf));
  const unique = new Set();
  const encoder = new TextEncoder();
  const result = [];
  let ids = 0;
  let bytes = 2;  // JSON array brackets
  for (let i = entries.length - 1; i >= 0; i--) {
    const value = entries[i];
    const key = typeof value === "string" ? value : Array.isArray(value) && value.length >= 3
      ? value.slice(0, 3).map((s) => String(s).trim().toLowerCase()).join("\u241f") : "";
    const short = /^[0-9a-f]{16}$/.test(key);
    if (!key || unique.has(key) || (short ? ids >= SEEN_ID_CAP : result.length - ids >= SEEN_CAP)) continue;
    const cost = encoder.encode(JSON.stringify(key)).length + 1;
    if (cost + 2 > SEEN_BYTES) continue;
    if (bytes + cost > SEEN_BYTES) break;
    bytes += cost;
    unique.add(key);
    ids += short;
    result.push(key);
  }
  return result.reverse();
}
const rememberSeen = (questions) => store.set("seen", recentSeen(store.get("seen", []), questions));

// ---- sound: small synthesised cues, nothing downloaded ----
let audio = null;
const tone = (freq, start, length, type, gain) => {
  if (!prefs.sound) return;
  try {
    audio = audio || new (window.AudioContext || window.webkitAudioContext)();
    if (audio.state === "suspended") audio.resume();
    const osc = audio.createOscillator(), amp = audio.createGain(), t = audio.currentTime + start;
    osc.type = type || "sine"; osc.frequency.setValueAtTime(freq, t);
    amp.gain.setValueAtTime(0.0001, t);
    amp.gain.exponentialRampToValueAtTime(gain || 0.12, t + 0.015);
    amp.gain.exponentialRampToValueAtTime(0.0001, t + length);
    osc.connect(amp).connect(audio.destination); osc.start(t); osc.stop(t + length + 0.02);
  } catch (_) { /* sound is a nicety */ }
};
const sfx = {
  tap: () => tone(520, 0, 0.06, "triangle", 0.06),
  right: () => { tone(523, 0, 0.12, "triangle"); tone(659, 0.09, 0.12, "triangle"); tone(784, 0.18, 0.22, "triangle"); },
  wrong: () => { tone(196, 0, 0.18, "sawtooth", 0.07); tone(147, 0.12, 0.26, "sawtooth", 0.07); },
  tick: () => tone(880, 0, 0.04, "square", 0.04),
  join: () => { tone(660, 0, 0.08, "sine"); tone(990, 0.08, 0.12, "sine"); },
  win: () => [523, 659, 784, 1047, 784, 1047].forEach((f, i) => tone(f, i * 0.11, 0.2, "triangle", 0.13)),
};
const buzz = (pattern) => { try { if (navigator.vibrate) navigator.vibrate(pattern); } catch (_) { /* no haptics */ } };

// ---- confetti ----
const confetti = (amount) => {
  if (calm()) return;
  const canvas = document.getElementById("fx"), ctx = canvas.getContext("2d");
  const ratio = Math.min(2, window.devicePixelRatio || 1);
  canvas.width = innerWidth * ratio; canvas.height = innerHeight * ratio; ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  const bits = Array.from({length: amount || 120}, () => ({
    x: innerWidth / 2 + (Math.random() - 0.5) * 120, y: innerHeight * 0.35, vx: (Math.random() - 0.5) * 14, vy: -Math.random() * 13 - 4,
    size: 5 + Math.random() * 6, spin: Math.random() * 6, color: TONES[Math.floor(Math.random() * 5)]}));
  const began = performance.now();
  const frame = (now) => {
    const age = now - began;
    ctx.clearRect(0, 0, innerWidth, innerHeight);
    if (age > 2600) return;
    for (const bit of bits) {
      bit.vy += 0.32; bit.x += bit.vx; bit.y += bit.vy; bit.vx *= 0.99; bit.spin += 0.2;
      ctx.save(); ctx.globalAlpha = clamp(1 - (age - 1800) / 800, 0, 1); ctx.translate(bit.x, bit.y); ctx.rotate(bit.spin);
      ctx.fillStyle = bit.color; ctx.fillRect(-bit.size / 2, -bit.size / 3, bit.size, bit.size * 0.66); ctx.restore();
    }
    requestAnimationFrame(frame);
  };
  requestAnimationFrame(frame);
};

// ---- server ----
const api = async (method, path, body, headers, signal) => {
  const options = {method, headers: Object.assign({}, headers || {}), cache: "no-store", credentials: "same-origin"};
  if (signal) options.signal = signal;
  if (body !== undefined) { options.headers["Content-Type"] = "application/json"; options.body = JSON.stringify(body); }
  let response;
  try { response = await fetch(API + path, options); }
  catch (_) { const error = new Error("Can't reach SmoothCast. Check the Wi-Fi and try again."); error.status = 0; throw error; }
  let data = null;
  try { data = await response.json(); } catch (_) { data = null; }
  if (!response.ok) { const error = new Error((data && data.error) || "Something went wrong (" + response.status + ")."); error.status = response.status; throw error; }
  return data || {};
};

// ---- screens, sheets, toasts ----
let leaving = [];
const onLeave = (fn) => { leaving.push(fn); };
const every = (ms, fn) => { const id = setInterval(fn, ms); onLeave(() => clearInterval(id)); return id; };
const show = (...nodes) => {
  for (const fn of leaving.splice(0)) { try { fn(); } catch (_) { /* a cleanup must not block navigation */ } }
  view.replaceChildren(...nodes.flat().filter(Boolean));
  view.style.animation = "none"; void view.offsetWidth; view.style.animation = "";
  window.scrollTo(0, 0);
};
let toastTimer = 0;
const toast = (text) => {
  document.querySelectorAll(".toast").forEach((el) => el.remove());
  const el = h("div", {class: "toast", role: "status", text});
  document.body.append(el); clearTimeout(toastTimer); toastTimer = setTimeout(() => el.remove(), 3200);
};
const closeSheet = () => { layer.replaceChildren(); document.removeEventListener("keydown", sheetKeys); };
function sheetKeys(event) { if (event.key === "Escape") closeSheet(); }
const sheet = (title, ...kids) => {
  const box = h("div", {class: "sheet", role: "dialog", "aria-modal": "true", "aria-label": title},
    h("div", {class: "row"}, h("h2", {class: "grow", text: title}), h("button", {class: "icon-btn", type: "button", "aria-label": "Close", text: "✕", onclick: closeSheet})), kids);
  const scrim = h("div", {class: "scrim", onclick: (event) => { if (event.target === scrim) closeSheet(); }}, box);
  layer.replaceChildren(scrim);
  document.addEventListener("keydown", sheetKeys);
  const first = box.querySelector("input, .btn.primary, button.chip");
  if (first) first.focus({preventScroll: true});
  return box;
};
const chipGroup = (label, options, current, pick) => {
  const group = h("div", {class: "chips", role: "radiogroup", "aria-label": label});
  const paint = (value) => group.querySelectorAll(".chip").forEach((chip) => chip.setAttribute("aria-checked", String(chip.dataset.value === String(value))));
  for (const [value, text] of options) {
    group.append(h("button", {class: "chip", type: "button", role: "radio", "data-value": String(value), text,
      onclick: () => { sfx.tap(); paint(value); pick(value); }}));
  }
  paint(current);
  return h("div", {class: "field"}, h("span", {text: label}), group);
};
const toggle = (title, note, on, change) => {
  const button = h("button", {class: "switch", type: "button", role: "switch", "aria-checked": String(!!on),
    onclick: () => { const next = button.getAttribute("aria-checked") !== "true"; button.setAttribute("aria-checked", String(next)); sfx.tap(); change(next); }},
    h("span", {}, h("b", {text: title}), note ? h("small", {text: note}) : null), h("span", {class: "knob"}));
  return button;
};

// ---- who am I ----
const askName = (then) => {
  const input = h("input", {class: "input", maxlength: "32", autocomplete: "nickname", placeholder: "Your name", value: profile.name, "aria-label": "Your name"});
  const save = () => {
    const name = cleanName(input.value);
    if (!name) { input.focus(); return; }
    profile.name = name; store.set("profile", profile); closeSheet(); if (then) then(); else home();
  };
  input.addEventListener("keydown", (event) => { if (event.key === "Enter") save(); });
  sheet("What should we call you?", h("p", {class: "muted", text: "Shown on scoreboards and to other players on this Wi-Fi."}), input,
    h("button", {class: "btn primary wide", type: "button", text: "Save", onclick: save}));
};
const needName = (then) => { if (profile.name) then(); else askName(then); };

// ---- question sources ----
let sources = {online: false, bank_size: 0, catalogue_size: 0, topics: [], sources: [], refilling: false, available: true, forced_off: false};
const paintLive = () => {
  const pill = document.getElementById("live"), text = document.getElementById("live-text");
  const live = sources.online && sources.bank_size > 0;
  pill.classList.toggle("on", live); pill.classList.toggle("busy", sources.online && !live && sources.refilling);
  text.textContent = live ? "Live · " + fmt(sources.bank_size + sources.catalogue_size) + " questions"
    : sources.online && sources.refilling ? "Fetching live questions…"
    : sources.online ? "Built-in deck · " + fmt(sources.catalogue_size) : "Offline · " + fmt(sources.catalogue_size) + " questions";
};
const loadSources = async () => {
  try { sources = await api("GET", "/sources"); paintLive(); } catch (_) { /* the pill keeps its last state */ }
  return sources;
};
const sourceSheet = () => {
  const rows = h("div", {});
  const paint = () => {
    rows.replaceChildren(...sources.sources.map((s) => h("div", {class: "srcrow"},
      h("span", {class: "dot" + (s.state === "ok" ? " on" : ""), style: s.state === "down" ? {background: "var(--bad)"} : null}),
      h("div", {class: "grow"}, h("b", {text: s.label}), h("small", {style: {display: "block"}, text: s.host})),
      h("small", {text: s.state === "ok" ? "+" + fmt(s.added) + " questions" : s.state === "down" ? s.note + ", retry in " + Math.ceil(s.retry_in / 60) + " min"
        : s.state === "off" ? "off" : "waiting"}))));
  };
  paint();
  const summary = h("p", {class: "muted small"});
  const describe = () => { summary.textContent = fmt(sources.bank_size) + " live questions saved on this SmoothCast, plus " + fmt(sources.catalogue_size) + " built in that always work with no internet."; };
  describe();
  const refresh = setInterval(async () => { if (!layer.contains(rows)) { clearInterval(refresh); return; } await loadSources(); paint(); describe(); }, 3000);
  sheet("Question sources",
    h("p", {class: "muted", text: "SuperQuiz tops up from free public quiz sources while you play. Only the question request leaves this network; nothing about you or your library is sent."}),
    sources.forced_off ? h("div", {class: "banner warn", text: "Live sources are switched off for this computer by its owner."})
      : sources.can_switch === false ? h("p", {class: "muted small", text: "Only the computer running SmoothCast can switch live sources on or off."})
      : toggle("Live sources", "Fetch new questions from the internet", sources.online, async (on) => {
        try { sources = await api("POST", "/sources", {online: on}); paintLive(); paint(); describe(); } catch (error) { toast(error.message); }
      }),
    summary, rows);
};
document.getElementById("live").addEventListener("click", sourceSheet);

// ---- settings ----
const settingsSheet = () => {
  sheet("Settings","""
