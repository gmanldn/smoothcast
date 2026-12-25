"""SuperQuiz page, style and markup (#9442). One slice of ``superquiz_page.HTML``; split only to keep modules small.

Ported from the owner's actifix ``superquiz`` module 1.3.6 (GPL-3.0-or-later).
"""
from __future__ import annotations

PART = r"""<!doctype html>
<html lang="en" data-superquiz-version="$version" data-cache-buster="$cache_buster">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta http-equiv="Cache-Control" content="no-store, no-cache, must-revalidate, max-age=0">
  <meta http-equiv="Pragma" content="no-cache">
  <meta http-equiv="Expires" content="0">
  <title>SuperQuiz · SmoothCast</title>
  <meta name="theme-color" content="#141A21">
  <style>
    :root { color-scheme: dark; --bg-1:#141A21; --bg-2:#19222B; --bg-3:#202830; --panel:rgba(32,40,48,.86); --panel-border:rgba(126,140,153,.38); --text:#F4F7FB; --muted:rgba(190,201,211,.94); --accent:#32CFDB; --good:#7EE0A2; --bad:#FFB4A9; --shadow:0 18px 48px rgba(0,0,0,.34); --radius:14px; }
    * { box-sizing: border-box; }
    body { margin:0; font-family:system-ui,-apple-system,"Segoe UI",sans-serif; background:radial-gradient(circle at top left,rgba(50,207,219,.25),transparent 32%),radial-gradient(circle at top right,rgba(66,166,255,.14),transparent 28%),linear-gradient(160deg,var(--bg-1),var(--bg-2) 50%,var(--bg-3)); color:var(--text); min-height:100vh; }
    .shell { max-width:1180px; margin:0 auto; padding:40px 20px 72px; }
    .hero { display:block; margin-bottom:12px; }
    .brand,.hero-chipset,.panel,.score-card,.feedback,.settings-panel { border-radius:var(--radius); background:var(--panel); border:1px solid var(--panel-border); box-shadow:var(--shadow); backdrop-filter:blur(14px); }
    .brand { padding:18px 22px; position:relative; }
    .top-actions { position:absolute; top:18px; right:18px; display:flex; gap:10px; align-items:center; }
    .icon-btn { width:44px; height:44px; border-radius:999px; border:1px solid rgba(255,255,255,.14); background:rgba(255,255,255,.08); color:var(--text); cursor:pointer; font-size:1.2rem; }
    .version-pill { display:inline-flex; align-items:center; padding:8px 12px; border-radius:999px; background:rgba(50,207,219,.13); color:var(--accent); font-size:.8rem; letter-spacing:.04em; }
    .eyebrow { margin:0 0 10px; text-transform:uppercase; letter-spacing:.26em; font-size:.74rem; color:var(--accent); }
    h1 { margin:0; font-size:clamp(2rem,5vw,3rem); letter-spacing:-.05em; line-height:1.1; }
    .lead { margin:8px 0 0; max-width:44rem; line-height:1.5; color:var(--muted); font-size:1rem; }
    .hero-aside,.hero-chipset,.player-slot-fields,.control,.question-shell { display:grid; gap:12px; }
    .hero-chipset,.panel,.settings-panel { padding:22px; }
    .chip { display:inline-flex; align-items:center; gap:8px; padding:10px 14px; border-radius:999px; background:rgba(255,255,255,.08); color:var(--text); font-size:.92rem; line-height:1; }
    .chip strong { color:var(--accent); }
    .panel { margin-top:18px; }
    .panel-title { display:flex; align-items:center; justify-content:space-between; gap:12px; margin-bottom:16px; }
    .panel-title h2 { margin:0; font-size:1.2rem; letter-spacing:-.03em; }
    .panel-title span,.player-slot-label,.control-label,.score-meta,.muted-note,.question-meta,.question-copy { color:var(--muted); }
    .player-grid,.scoreboard,.choices { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:12px; }
    .player-slot { display:flex; gap:12px; align-items:center; padding:14px; border-radius:18px; background:rgba(255,255,255,.05); border:1px solid rgba(255,255,255,.08); }
    .player-slot-badge { width:42px; height:42px; display:inline-flex; align-items:center; justify-content:center; border-radius:14px; background:linear-gradient(135deg,rgba(50,207,219,.22),rgba(245,196,81,.18)); font-weight:700; flex:none; }
    .player-slot-label,.control-label { font-size:.84rem; letter-spacing:.04em; text-transform:uppercase; }
    input,select { width:100%; border:1px solid rgba(255,255,255,.12); border-radius:14px; background:rgba(20,26,33,.9); color:var(--text); padding:12px 14px; font:inherit; }
    input:focus,select:focus,button:focus { outline:2px solid rgba(50,207,219,.55); outline-offset:2px; }
    .setup-controls { display:grid; grid-template-columns:1fr 1fr auto auto auto; gap:12px; align-items:end; margin-top:16px; }
    .primary-btn,.secondary-btn,.answer-btn { border:0; cursor:pointer; transition:transform 160ms ease,box-shadow 160ms ease,opacity 160ms ease; }
    .primary-btn,.secondary-btn { min-height:48px; padding:0 18px; border-radius:14px; font-weight:700; }
    .primary-btn { color:#102128; background:linear-gradient(135deg,var(--accent),#E0F3F5); box-shadow:0 12px 32px rgba(50,207,219,.24); }
    .secondary-btn { color:var(--text); background:rgba(255,255,255,.08); }
    .primary-btn:hover,.secondary-btn:hover,.answer-btn:hover,.icon-btn:hover { transform:translateY(-1px); }
    .game-grid { display:grid; grid-template-columns:minmax(220px,.6fr) minmax(0,1.4fr); gap:12px; margin-top:12px; }
    .game-grid[hidden] { display:none; }
    .solo-progress { width:100%; height:8px; accent-color:var(--accent); }
    #solo-table-game .question-shell { grid-column:1; grid-row:1; }
    @media (min-width:981px) { #solo-table-game { grid-template-columns:minmax(0,1.7fr) minmax(200px,.6fr); } #solo-table-game > article:first-child { grid-column:2; grid-row:1; } }
    #solo-table-game .answer-btn:focus-visible { outline:3px solid var(--accent); outline-offset:3px; }
    .quiz-modes { display:flex; flex-wrap:wrap; gap:8px 18px; margin:12px 0 0; font-size:.86rem; color:var(--muted); }
    .quiz-modes a { color:var(--accent); }
    .quiz-launch { display:grid; grid-template-columns:minmax(0,1.5fr) minmax(0,1fr); gap:10px; margin:12px 0 16px; }
    .table-options { border-top:1px solid var(--panel-border); padding:12px 0; margin-top:4px; }
    .table-options summary { cursor:pointer; font-weight:700; padding:8px 0; color:var(--accent); }
    .table-options .player-grid { margin:10px 0; }
    .table-options #start-match { width:100%; }
    #solo-table-setup[hidden] { display:none; }
    .quiz-launch button { display:grid; gap:4px; text-align:left; align-content:center; min-height:72px; padding:12px 14px; }
    .quiz-launch button span { font-size:.8rem; font-weight:400; line-height:1.3; }
    .quiz-launch button strong { font-size:1.08rem; }
    .quiz-launch button:disabled { opacity:.55; cursor:wait; transform:none; }
    .round-presets { display:grid; grid-template-columns:repeat(4,minmax(0,1fr)); gap:8px; margin:12px 0; }
    .round-preset { display:grid; gap:3px; text-align:center; padding:12px 6px; border:1px solid var(--panel-border); border-radius:14px; color:var(--text); background:rgba(255,255,255,.05); font:inherit; cursor:pointer; min-height:58px; }
    .round-preset strong { font-size:1.02rem; }
    .round-preset small { color:var(--muted); }
    .round-preset[aria-pressed="true"] { border-color:var(--accent); background:rgba(50,207,219,.13); box-shadow:inset 0 0 0 1px var(--accent); }
    #solo-table-setup { padding:16px 20px; }
    #solo-table-setup .panel-title { margin-bottom:8px; }
    #solo-table-setup .setup-controls { margin-top:8px; grid-template-columns:1fr; }
    #solo-table-setup .round-presets { margin:8px 0; }
    #solo-table-setup .round-preset { min-height:44px; padding:6px; }
    #solo-table-setup .quiz-launch { margin:10px 0; grid-template-columns:2fr 1fr; }
    #solo-table-setup .quiz-launch button { min-height:48px; padding:8px 12px; }
    #solo-table-setup .table-options { padding:4px 0; margin:0; }
    #solo-table-setup .table-options summary { padding:10px 0; }
    .advanced-quiz { border-top:1px solid var(--panel-border); margin-top:6px; }
    .advanced-quiz summary { cursor:pointer; padding:12px 0; color:var(--accent); font-weight:700; }
    .advanced-quiz[open] summary { margin-bottom:4px; }
    #solo-table-setup .solo-config { margin:6px 0; }
    #solo-table-setup .solo-options { border-top:0; margin:0; padding:0 0 10px; }
    #solo-table-setup .solo-options .format-chip { margin:0; }
    #solo-table-setup .solo-options input[type="checkbox"] { flex:none; }
    @media (max-width:520px) { #solo-table-setup { padding:12px; } #solo-table-setup .quiz-launch { grid-template-columns:1fr 1fr; } #solo-table-setup .quiz-launch button strong { font-size:.96rem; } }
    .solo-options { border-top:1px solid var(--panel-border); padding-top:12px; margin-top:14px; display:grid; grid-template-columns:1fr 1fr; gap:12px; align-items:end; }
    .solo-options .format-chip { min-height:48px; border-radius:14px; }
    .solo-config { margin:10px 0 0; color:var(--muted); font-size:.9rem; }
    .solo-hud { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:8px; margin:0 0 10px; }
    .solo-hud > div { background:rgba(50,207,219,.06); border:1px solid var(--panel-border); padding:10px 12px; border-radius:14px; }
    .solo-hud span { display:block; color:var(--muted); font-size:.77rem; }
    .solo-hud strong { display:block; font-size:1.45rem; line-height:1.35; font-variant-numeric:tabular-nums; color:var(--accent); }
    #solo-table-game .answer-btn { position:relative; padding-left:54px; font:inherit; font-weight:600; }
    #solo-table-game .answer-btn::before { content:attr(data-answer-key); position:absolute; left:14px; top:50%; transform:translateY(-50%); width:28px; height:28px; display:grid; place-items:center; border-radius:8px; background:rgba(50,207,219,.12); color:var(--accent); font-size:.8rem; }
    #solo-table-game .answer-btn:disabled { cursor:default; transform:none; }
    #solo-table-game .scoreboard { grid-template-columns:1fr; }
    #solo-table-game .score-card { min-height:0; padding:12px; gap:5px; }
    #solo-table-game .score-card.active::after { content:""; }
    @media (max-width:520px) { .round-presets { grid-template-columns:repeat(2,minmax(0,1fr)); } .solo-options { grid-template-columns:1fr; } .solo-hud > div { padding:8px; } }
    @media (max-width:520px) { .quiz-launch { grid-template-columns:1fr; } .quiz-launch button { min-height:54px; } }
    #solo-table-setup .setup-controls { grid-template-columns:repeat(2,minmax(0,1fr)); }
    #solo-table-setup .setup-controls button { min-height:44px; }
    @media (max-width:520px) { #solo-table-setup .setup-controls { grid-template-columns:1fr; } }
    @media (max-width:980px) { #solo-table-game .question-shell { grid-row:1; } }
    .score-card { padding:16px; display:grid; gap:10px; min-height:130px; position:relative; overflow:hidden; }
    .score-card.active { border-color:rgba(50,207,219,.55); box-shadow:0 18px 44px rgba(50,207,219,.14); }
    .score-card.active::after { content:"Now playing"; position:absolute; top:12px; right:12px; font-size:.72rem; color:var(--accent); text-transform:uppercase; letter-spacing:.12em; }
    .score-card h3 { margin:0; font-size:1.1rem; letter-spacing:-.03em; }
    .score-pill { display:inline-flex; align-items:center; justify-content:center; width:fit-content; min-width:84px; padding:10px 14px; border-radius:999px; background:rgba(255,255,255,.08); font-size:1.2rem; font-weight:700; }
    .score-meta,.muted-note,.question-copy { font-size:.94rem; line-height:1.6; }
    .question-meta { display:flex; flex-wrap:wrap; gap:10px; justify-content:space-between; align-items:center; margin-bottom:14px; font-size:.92rem; }
    .question-card h2 { margin:0 0 10px; font-size:clamp(1.45rem,3vw,2.2rem); letter-spacing:-.04em; line-height:1.1; }
    .answer-btn { padding:16px; border-radius:18px; background:linear-gradient(180deg,rgba(255,255,255,.12),rgba(255,255,255,.06)); color:var(--text); text-align:left; min-height:74px; border:1px solid rgba(255,255,255,.1); line-height:1.45; }
    .answer-btn.correct { border-color:rgba(126,224,162,.6); box-shadow:0 12px 30px rgba(126,224,162,.12); }
    .answer-btn.wrong { border-color:rgba(255,180,169,.6); opacity:.78; }
    .feedback { padding:16px 18px; margin-top:16px; display:none; line-height:1.6; }
    .feedback.visible { display:block; }
    .feedback.good { border-color:rgba(126,224,162,.45); }
    .feedback.bad { border-color:rgba(255,180,169,.45); }
    .question-actions,.settings-actions { display:flex; justify-content:space-between; align-items:center; gap:12px; margin-top:16px; flex-wrap:wrap; }
    .empty-state { padding:20px; color:var(--muted); border-radius:18px; background:rgba(255,255,255,.05); border:1px dashed rgba(255,255,255,.12); }
    .settings-panel { display:none; margin-top:18px; }
    .settings-panel.visible { display:block; }
    .settings-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin-top:14px; }
    .setting-card { padding:14px; border-radius:16px; background:rgba(255,255,255,.06); border:1px solid rgba(255,255,255,.1); }
    .setting-card strong { display:block; color:var(--accent); margin-bottom:6px; }
    .room-grid { display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:14px; }
    .room-card { padding:18px; border:1px solid rgba(255,255,255,.1); border-radius:18px; background:rgba(255,255,255,.045); }
    .room-card h3 { margin:0 0 8px; }
    .room-options { display:flex; flex-wrap:wrap; gap:10px; margin:14px 0; }
    .format-chip { display:flex; gap:8px; align-items:center; padding:9px 12px; border-radius:999px; background:rgba(255,255,255,.07); color:var(--muted); }
    .format-chip input { width:auto; accent-color:var(--accent); }
    .join-link { display:flex; gap:8px; margin-top:12px; }
    .join-link input { font-family:ui-monospace,monospace; }
    .room-game { display:none; margin-top:16px; }
    .room-game.visible { display:block; }
    .in-room .shell { max-width:880px; }
    .invite-banner { padding:22px 24px; border:1px solid rgba(50,207,219,.35); border-radius:18px; background:linear-gradient(125deg,rgba(50,207,219,.14),rgba(126,224,162,.06)); margin-bottom:16px; }
    .invite-banner p { color:var(--muted); line-height:1.55; margin:0; }
    .in-room .shell > section:not(#wifi-room-panel),
    .in-room #wifi-room-panel > .panel-title span { display:none; }
    .in-room #wifi-room-panel { margin-top:0; }
    .in-room #wifi-room-panel > .panel-title h2 { color:var(--accent); }
    #room-question-text { font-size:clamp(1.4rem,4vw,2.2rem); overflow-wrap:anywhere; }
    .room-player { overflow-wrap:anywhere; }
    /* First-time guest arriving from an invitation: join form first, nothing else. */
    .invite-banner,.invite-only { display:none; }
    .invite-banner { grid-column:1/-1; }
    .invite-banner h3 { margin:0 0 8px; font-size:clamp(1.4rem,5vw,2rem); }
    .invite-mode .invite-banner,.invite-mode .invite-only { display:block; }
    .invite-mode .shell > section:not(#wifi-room-panel),
    .invite-mode #wifi-room-panel > .panel-title span,
    .invite-mode #host-room-card,
    .invite-mode #room-code-control { display:none; }
    .invite-mode .shell { max-width:560px; padding-top:24px; }
    .invite-mode #wifi-room-panel { margin-top:0; }
    .room-game.reconnecting .answer-btn { opacity:.6; cursor:not-allowed; }
    .room-review { margin-top:18px; }
    .room-replay { margin-top:18px; display:flex; flex-direction:column; gap:8px; align-items:flex-start; }
    .room-replay .primary-btn { min-height:48px; }
    .room-review-bar { display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; }
    .room-review-bar h3 { margin:0; }
    .room-review-tools { display:flex; gap:10px; flex-wrap:wrap; margin-top:12px; }
    .room-review-list { list-style:none; margin:12px 0 0; padding:0; display:grid; gap:12px; }
    .review-card { padding:16px; border-radius:16px; background:rgba(255,255,255,.05); border:1px solid rgba(255,255,255,.1); border-inline-start-width:5px; }
    .review-card.correct { border-inline-start-color:var(--good); }
    .review-card.incorrect { border-inline-start-color:var(--bad); }
    .review-card.unanswered { border-inline-start-color:#F5C451; }
    .review-head { display:flex; flex-wrap:wrap; gap:10px; align-items:center; color:var(--muted); font-size:.88rem; }
    .review-badge { font-weight:800; color:var(--text); }
    .review-card p { margin:8px 0 0; line-height:1.55; overflow-wrap:anywhere; }
    .review-prompt { font-size:1.08rem; font-weight:700; }
    .review-explanation,.review-source { color:var(--muted); font-size:.92rem; }
    .invite-mode #room-lobby { grid-template-columns:minmax(0,1fr); }
    .invite-mode #join-room { width:100%; min-height:52px; color:#102128; background:linear-gradient(135deg,var(--accent),#E0F3F5); }
    .invite-mode .invite-only { margin-top:12px; }
    @media (max-width:760px) {
      .room-game > .panel-title { align-items:flex-start; flex-direction:column; }
      .room-game .room-invite-header { width:100%; }
    }
    .room-question { padding:18px; border-radius:18px; background:rgba(255,255,255,.05); border:1px solid rgba(255,255,255,.1); }
    .room-roster { display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:8px; margin:14px 0; }
    .room-player { padding:10px 12px; border-radius:13px; background:rgba(255,255,255,.07); }
    .room-roster.results { grid-template-columns:minmax(0,1fr); }
    .result-row { display:grid; grid-template-columns:3ch minmax(0,1fr) auto; align-items:center; gap:12px; padding:14px 16px; border-radius:12px; background:rgba(255,255,255,.07); }
    .result-row strong { overflow-wrap:anywhere; }
    .result-row.leader { background:linear-gradient(100deg,#423516,#24394A); border-inline-start:4px solid #F5C451; }
    .result-row span { font-variant-numeric:tabular-nums; }
    .room-player strong { color:var(--accent); }
    .room-player .ready-mark { display:inline-flex; padding:3px 8px; margin-inline-start:8px; border-radius:999px; border:1px solid rgba(255,255,255,.14); font-size:.74rem; color:var(--muted); }
    /* Keep branding and setup above the fold; the quiz stage is the event. */
    main.shell { padding-top:12px; }
    .hero { margin-bottom:6px; }
    .brand { display:flex; align-items:center; gap:12px; padding:6px 12px; border-radius:16px; }
    .brand h1 { font-size:clamp(1.25rem,3vw,1.65rem); margin-right:auto; line-height:1.2; }
    .brand .top-actions { position:static; order:3; margin:0; gap:6px; }
    .brand .icon-btn { width:36px; height:36px; }
    .brand .version-pill { padding:4px 7px; font-size:.7rem; }
    .brand-wifi { color:var(--accent); text-decoration:none; font-size:.8rem; white-space:nowrap; }
    #solo-table-setup { margin-top:6px; padding:12px 16px; }
    #solo-table-setup .panel-title { margin-bottom:4px; }
    #solo-table-setup .setup-controls { margin-top:4px; }
    #solo-table-setup .setup-controls .control { grid-template-columns:auto minmax(0,1fr); align-items:center; }
    #solo-table-setup .round-presets { margin:6px 0; }
    #solo-table-setup .solo-config { font-size:.78rem; margin:4px 0; }
    #solo-table-setup .quiz-launch { margin:6px 0; }
    #solo-table-setup #start-solo { min-height:56px; background:linear-gradient(110deg,#32CFDB,#E0F3F5 48%,#42A6FF); box-shadow:0 6px 24px rgba(50,207,219,.25); }
    #solo-table-setup #start-solo strong { font-size:1.25rem; letter-spacing:-.025em; }
    #solo-table-setup .table-options summary,.advanced-quiz summary { padding:7px 0; }
    #solo-table-game:not([hidden]) .question-shell { animation:quiz-arrival .42s cubic-bezier(.16,1,.3,1) both; }
    @keyframes quiz-arrival { from { opacity:0; transform:translateY(10px) scale(.99); } to { opacity:1; transform:none; } }
    #solo-table-game[aria-busy="true"] #question-text { color:var(--accent); font-size:clamp(1.8rem,4vw,3rem); }
    #solo-table-game[aria-busy="true"] .solo-progress { animation:quiz-ready-pulse 1s ease-in-out infinite alternate; }
    @keyframes quiz-ready-pulse { from { opacity:.45; } to { opacity:1; } }
    @media (max-width:520px) { .brand { gap:6px; padding:5px 8px; } .brand .version-pill { display:none; } #solo-table-setup .panel-title > span { display:none; } #solo-table-setup { padding:10px; } #solo-table-setup #start-solo strong { font-size:1.05rem; } }
    @media (prefers-reduced-motion:reduce) { #solo-table-game:not([hidden]) .question-shell,#solo-table-game[aria-busy="true"] .solo-progress { animation:none; } }
    .hero-cta { display:inline-flex; align-items:center; min-height:44px; padding:10px 18px; text-decoration:none; }
    html { scroll-behavior:smooth; }
    @media (prefers-reduced-motion: reduce) { html { scroll-behavior:auto; } }
    .discovery { margin:0 0 14px; }
    body.invite-mode .discovery { display:none; }
    body:not(.invite-mode) label.control[for="room-host-name"], body:not(.invite-mode) label.control[for="room-player-name"] { display:none; }
    .room-card > .control, .room-card > label.control { margin-top:14px; }
    .profile-card { margin:0 0 14px; padding:12px 14px; border-radius:14px; border:1px solid rgba(255,255,255,.14); background:rgba(255,255,255,.05); }
    .profile-card.needs-name { border-color:rgba(245,196,81,.7); }
    body.invite-mode .profile-card, body.in-room .profile-card { display:none; }
    .room-qr { width:min(220px,60vw); margin:10px auto; border-radius:12px; overflow:hidden; background:#fff; }
    .room-qr svg { display:block; width:100%; height:auto; }
    .open-rooms { margin:10px 0; }
    .open-room { display:flex; width:100%; justify-content:space-between; gap:8px; align-items:center; text-align:start; margin:6px 0; min-height:44px; }
    .presence-invites { margin:10px 0; padding:10px 12px; border-radius:13px; border:1px solid rgba(126,224,162,.55); background:rgba(126,224,162,.1); }
    .presence-invites .invite-row { display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between; margin:4px 0; }
    .lan-players { padding:10px 12px; border-radius:14px; border:1px solid rgba(255,255,255,.12); background:rgba(255,255,255,.04); }
    .nearby-chip { display:flex; align-items:center; justify-content:space-between; gap:10px; padding:6px 6px 6px 14px; margin:6px 0; border-radius:12px; background:rgba(255,255,255,.07); }
    .nearby-chip button { min-height:44px; padding:6px 14px; }
    .open-room small { color:var(--muted); }
    .room-player .remove-player { margin-inline-start:8px; padding:3px 10px; font-size:.74rem; min-height:32px; }
    .room-player .ready-mark.yes { color:#D9F6E3; border-color:rgba(126,224,162,.55); background:rgba(126,224,162,.1); }
    .room-ready-card { display:flex; gap:14px; flex-wrap:wrap; align-items:center; justify-content:space-between; margin:12px 0; border:1px solid rgba(50,207,219,.2); background:rgba(50,207,219,.055); border-radius:16px; padding:15px; }
    .room-ready-card strong { display:block; }
    .room-ready-card small { display:block; color:var(--muted); margin-top:4px; }
    .room-ready-card .primary-btn { flex:0 0 auto; }
    .room-join-help { margin-top:12px; color:var(--muted); }
    .room-join-help summary { cursor:pointer; color:var(--accent); font-weight:700; }
    .room-join-help ol { padding-left:22px; line-height:1.65; }
    .answer-reveal .answer-progress { height:6px; margin-top:14px; border-radius:999px; overflow:hidden; background:rgba(255,255,255,.17); }
    .answer-reveal .answer-progress span { display:block; height:100%; width:100%; background:var(--good); border-radius:inherit; transition:width .25s linear; }
    .answer-reveal .answer-verdict { font-weight:750; margin:8px 0 0; color:#D9F6E3; }
    .answer-reveal .answer-verdict.missed { color:#FFDAD4; }
    .room-setup-caption { font-size:.82rem; color:var(--muted); line-height:1.5; }
    @media (max-width:760px) { .room-ready-card { align-items:stretch; } .room-ready-card button { width:100%; } }
    .room-status { min-height:1.6em; margin:12px 0 0; color:var(--muted); }
    [hidden] { display:none !important; }
    .sr-only { position:absolute; width:1px; height:1px; padding:0; margin:-1px; overflow:hidden; clip:rect(0,0,0,0); white-space:nowrap; border:0; }
    .answer-input-row { display:flex; gap:10px; margin-top:12px; }
    .answer-reveal { display:none; margin:16px 0; padding:19px 22px; border-radius:18px; border:2px solid var(--good); background:linear-gradient(140deg,rgba(23,91,66,.45),rgba(36,57,74,.92)); box-shadow:0 14px 40px rgba(0,0,0,.2); }
    .answer-reveal.visible { display:block; }
    .answer-reveal .answer-eyebrow { display:block; color:#D9F6E3; font-size:.8rem; font-weight:800; letter-spacing:.12em; text-transform:uppercase; margin-bottom:8px; }
    .answer-reveal .answer-value { display:block; color:#fff; font-size:clamp(1.5rem,4vw,2.3rem); line-height:1.2; overflow-wrap:anywhere; }
    .answer-reveal .answer-detail { color:var(--text); margin:9px 0 0; line-height:1.55; }
    .answer-reveal .answer-note { display:block; margin-top:10px; color:#D9F6E3; font-size:.85rem; }
    .answer-btn.correct { background:rgba(44,131,91,.38); border:2px solid var(--good); font-weight:800; }
    .answer-btn.wrong { background:rgba(180,53,66,.25); border:2px solid var(--bad); }
    .room-invite-header { display:flex; align-items:center; flex-wrap:wrap; justify-content:space-between; gap:12px; }
    .room-code-pill { font-family:ui-monospace,monospace; font-size:1.45rem; font-weight:800; letter-spacing:.16em; border:1px solid rgba(50,207,219,.4); padding:7px 12px; border-radius:12px; color:var(--accent); background:rgba(50,207,219,.09); }
    .room-guide { margin:12px 0; padding-left:22px; line-height:1.65; color:var(--muted); }
    .room-guide li { padding-left:4px; }
    .network-notice { padding:12px; border-radius:12px; border:1px solid rgba(50,207,219,.25); background:rgba(50,207,219,.07); line-height:1.5; }
    .network-notice.warning { border-color:rgba(245,196,81,.6); background:rgba(245,196,81,.12); }
    .network-override { display:flex; flex-wrap:wrap; align-items:end; gap:8px; margin:14px 0; }
    .network-override .control { flex:1 1 190px; }
    .join-link input { min-width:0; }
    .network-override button { flex:0 0 auto; }
    .room-card .primary-btn:disabled,.room-card .secondary-btn:disabled { opacity:.55; cursor:wait; }
    @media (prefers-reduced-motion:reduce) { .primary-btn,.secondary-btn,.answer-btn { transition:none; } }
    @media (max-width:980px) { .hero,.game-grid,.settings-grid { grid-template-columns:1fr; } .top-actions { position:static; margin-bottom:12px; justify-content:flex-end; } }
    @media (max-width:760px) { .shell { padding:22px 14px 56px; } .player-grid,.choices,.setup-controls,.scoreboard,.room-grid { grid-template-columns:1fr; } .join-link,.answer-input-row { flex-direction:column; } }
  </style>
</head>
<body>
  <main class="shell">
    <section class="hero">
      <div class="brand">
        <div class="top-actions">
          <span class="version-pill" id="version-pill">v$version</span>
          <a id="sc-home" class="icon-btn" href="/" aria-label="Back to SmoothCast" title="Back to SmoothCast" style="text-decoration:none;display:inline-grid;place-items:center">⌂</a>
          <button id="settings-toggle" class="icon-btn" type="button" aria-label="Open SuperQuiz settings" title="Settings">⚙</button>
        </div>
        <h1>SuperQuiz</h1>
        <p id="sc-egg-tag" style="margin:2px 0 8px;color:var(--muted);font-size:.9rem">A SmoothCast easter egg · everything stays on this network</p>
        <a id="jump-to-wifi" class="brand-wifi" href="#wifi-room-panel">Wi-Fi games ↓</a>
      </div>
    </section>

    <section id="settings-panel" class="settings-panel" aria-live="polite">
      <div class="panel-title">
        <h2>Settings</h2>
        <span>Refresh and version controls</span>
      </div>
      <div class="settings-grid">
        <div class="setting-card"><strong>Current UI</strong><span id="settings-version">v$version</span></div>
        <div class="setting-card"><strong>Cache token</strong><span id="settings-cache-token">$cache_buster</span></div>
        <div class="setting-card"><strong>Server check</strong><span id="settings-server-version">Not checked yet</span></div>
        <div class="setting-card"><strong>Question bank</strong><span id="settings-question-bank">Not loaded yet</span></div>
      </div>
      <div class="settings-actions">
        <button id="check-version" class="secondary-btn" type="button">Check server version</button>
        <button id="hard-refresh" class="primary-btn" type="button">Hard refresh latest</button>
      </div>
      <p class="muted-note">Hard refresh reloads this module with a fresh cache-busting query string. Server responses also send no-store headers so Chrome should not keep old SuperQuiz HTML or stale question bank snapshots.</p>
    </section>

    <section class="panel" id="solo-table-setup">
      <div class="panel-title"><h2>Ready to play?</h2><span>Pick a topic or jump straight in.</span></div>
      <div class="setup-controls">
        <label class="control" for="quiz-category"><span class="control-label">Topic</span><select id="quiz-category">$category_options</select></label>
      </div>
      <div class="round-presets" role="group" aria-label="Round length presets">
        <button id="round-5" class="round-preset" type="button" aria-pressed="false"><strong>Quick</strong><small>5 questions</small></button>
        <button id="round-10" class="round-preset" type="button" aria-pressed="true"><strong>Classic</strong><small>10 questions</small></button>
        <button id="round-25" class="round-preset" type="button" aria-pressed="false"><strong>Challenge</strong><small>25 questions</small></button>
        <button id="round-50" class="round-preset" type="button" aria-pressed="false"><strong>Marathon</strong><small>50 questions</small></button>
      </div>
      <p class="solo-config" id="solo-config" aria-live="polite">All categories · 10 questions · Challenge</p>
      <div class="quiz-launch">
        <button id="start-solo" class="primary-btn" type="button"><strong>▶ Start quiz</strong><span id="solo-start-caption">10 questions · Challenge</span></button>
        <button id="solo-hundred" class="secondary-btn" type="button"><strong>Solo 100</strong><span>Endurance round</span></button>
      </div>
      <details class="table-options">
        <summary>Play at the table · 2–4 players</summary>
        <div class="player-grid">$player_slots</div>
        <button id="start-match" class="primary-btn" type="button">Start match</button>
      </details>
      <details id="solo-advanced" class="advanced-quiz">
        <summary>Customise quiz · difficulty, pace &amp; more</summary>
      <div class="solo-options">
        <label class="control" for="rounds-per-player"><span class="control-label">Questions per player (solo or table)</span><input id="rounds-per-player" type="number" min="1" max="100" value="10"></label>
        <label class="control" for="solo-difficulty"><span class="control-label">Difficulty</span><select id="solo-difficulty"><option value="challenge" selected>Challenge · curated adult trivia</option><option value="mixed">Mixed · includes warm-up questions</option><option value="easy">Easy · warm-up</option><option value="medium">Medium · classic trivia</option><option value="hard">Hard · expert challenge</option></select></label>
        <label class="control" for="solo-reveal-time"><span class="control-label">Answer reveal pace</span><select id="solo-reveal-time"><option value="2200">Quick · 2.2 seconds</option><option value="4000">Comfortable · 4 seconds</option><option value="6000">Relaxed · 6 seconds</option></select></label>
        <label class="format-chip"><input type="checkbox" id="manual-answer-advance"> Let me press Next instead</label>
        <label class="format-chip"><input type="checkbox" id="solo-hide-explanations"> Hide answer explanations</label>
        <label class="format-chip"><input type="checkbox" id="solo-disable-shortcuts"> Disable keyboard answers (1–4)</label>
        <button id="solo-defaults" class="secondary-btn" type="button">Restore defaults</button>
      </div>
      </details>
    </section>

    <section class="game-grid" id="solo-table-game" aria-label="Solo and table game" hidden>
      <article class="panel"><div class="panel-title"><h2>Scoreboard</h2><span id="scoreboard-note">Waiting for players</span></div><div id="scoreboard" class="scoreboard"></div></article>
      <article class="panel question-shell">
        <div class="question-meta"><span id="turn-label">Choose players to begin</span><span id="progress-label">0 / 0</span></div><progress id="solo-progress" class="solo-progress" aria-label="Questions completed" value="0" max="1"></progress>
        <div class="solo-hud" aria-label="Current player statistics">
          <div><span>Score</span><strong id="solo-score">0</strong></div>
          <div><span>Streak</span><strong id="solo-streak">0</strong></div>
          <div><span>Best streak</span><strong id="solo-best">0</strong></div>
        </div>
        <div class="question-card"><h2 id="question-text" tabindex="-1">SuperQuiz is ready for solo or multiplayer play.</h2><p id="question-copy" class="question-copy">Start a match to fetch questions and begin the flow.</p><div id="correct-answer-panel" class="answer-reveal" role="status" aria-live="polite" aria-atomic="true"><span class="answer-eyebrow">✓ Correct answer</span><strong id="correct-answer-value" class="answer-value"></strong><span id="correct-answer-note" class="answer-note"></span></div>
          <div id="choices" class="choices"></div>
        </div>
        <div id="feedback" class="feedback" aria-live="polite"></div>
        <div class="question-actions"><button id="reset-match" class="secondary-btn" type="button">Back to setup</button><button id="next-question" class="primary-btn" type="button" disabled>Next question</button><span id="batch-label" class="muted-note" style="margin:0;">The game will pull from the live question bank and top up from online sources.</span></div>
      </article>
    </section>

    <section class="panel" id="wifi-room-panel">
      <div class="panel-title"><div><h2 id="wifi-heading">Play together over Wi-Fi</h2><span>Host on this device, then share the join link with your group.</span></div><span class="chip">Up to 12 players</span></div>
      <div class="profile-card" id="profile-card">
        <label class="control" for="profile-name"><span class="control-label">Your profile name</span><input id="profile-name" maxlength="32" autocomplete="nickname" placeholder="Pick a name"></label>
        <p id="profile-status" class="muted-note" role="status" aria-live="polite"></p>
      </div>
      <div class="discovery" id="discovery">
    <div id="presence-invites" class="presence-invites" role="status" aria-live="polite" hidden></div>
    <div id="nearby-lobby" class="open-rooms lan-players">
      <span class="control-label" id="nearby-lobby-heading">Players on your LAN (0)</span>
      <div id="nearby-lobby-list" role="list"></div>
      <p class="muted-note nearby-empty" id="nearby-lobby-empty">No one else detected yet. Ask them to open SuperQuiz on this Wi-Fi (scan the QR code or use the link) and set a profile name.</p>
    </div>
    <div id="lan-servers" class="open-rooms" hidden>
      <span class="control-label">Other SuperQuiz games on this network</span>
      <div id="lan-servers-list" role="list"></div>
    </div>
    <div id="open-rooms" class="open-rooms" hidden>
      <span class="control-label">Open rooms on this network</span>
      <div id="open-rooms-list" role="list"></div>
    </div>
      </div>
      <div class="room-grid" id="room-lobby">
        <div class="invite-banner" id="invite-banner">
          <p class="eyebrow">You're invited</p>
          <h3 id="invite-heading" tabindex="-1">Room <span id="invite-code" class="room-code-pill" translate="no"></span></h3>
          <p class="muted-note">Enter your name to join this game. You only need to do this once.</p>
        </div>
        <div class="room-card" id="host-room-card">
          <h3>Host a room</h3>
          <p class="muted-note">Choose a round length and mix up to three answer styles. Questions are shuffled from online sources with a local fallback.</p>
          <label class="control" for="room-question-count"><span class="control-label">Questions</span><input id="room-question-count" type="number" min="3" max="30" value="12"></label>
          <label class="control" for="room-host-name"><span class="control-label">Your player name</span><input id="room-host-name" maxlength="32" autocomplete="nickname" value="Host"></label>
          <label class="control" for="room-category"><span class="control-label">Topic</span><select id="room-category">$category_options</select></label>
          <label class="control" for="room-reveal-seconds"><span class="control-label">Time to read the correct answer</span>
            <select id="room-reveal-seconds"><option value="3">3 seconds · Quick</option><option value="5" selected>5 seconds · Comfortable</option><option value="8">8 seconds · Relaxed</option></select>
            <span class="room-setup-caption">The host controls Next, but cannot skip the selected reading interval.</span>
          </label>
          <div class="room-options" aria-label="Question formats">
            <label class="format-chip"><input type="checkbox" name="room-format" value="multiple_choice" checked> Multiple choice</label>
            <label class="format-chip"><input type="checkbox" name="room-format" value="true_false" checked> True or false</label>
            <label class="format-chip"><input type="checkbox" name="room-format" value="short_answer" checked> Short answer</label>
          </div>
          <label class="format-chip"><input type="checkbox" id="room-listed" checked> Show this room to people on the network</label>
          <div class="network-notice" id="room-preflight-status" role="status">Checking whether this computer can advertise a Wi-Fi address…</div>
          <div class="room-invite-header">
            <button id="host-room" class="primary-btn" type="button">Create a room</button>
            <button id="room-check-lan" class="secondary-btn" type="button">Check LAN setup</button>
          </div>
        </div>
        <div class="room-card">
          <h3>Join a room</h3>
          <p class="muted-note">Connect to the <strong>same Wi-Fi</strong> as the host, open their link, or type the six-character code on the host's SuperQuiz address. No account is needed.</p>
          <label class="control" id="room-code-control" for="room-code"><span class="control-label">Room code</span><input id="room-code" inputmode="text" maxlength="6" autocomplete="off" autocapitalize="characters" spellcheck="false" placeholder="ABC234"></label>
          <label class="control" for="room-player-name"><span class="control-label">Your name</span><input id="room-player-name" maxlength="32" autocomplete="nickname" enterkeyhint="go" placeholder="What should we call you?"></label>
          <button id="join-room" class="secondary-btn" type="button">Join game</button>
          <p id="room-lobby-status" class="room-status" role="status" aria-live="polite"></p>
          <button id="invite-back" class="secondary-btn invite-only" type="button">Back to SuperQuiz</button>
        </div>
      </div>
      <div class="room-game" id="room-game">
        <div class="panel-title"><h3 id="room-heading">Your room</h3><div class="room-invite-header"><span id="room-progress">Waiting for players</span><button id="back-to-room-setup" class="secondary-btn" type="button">Back to setup</button></div></div>
        <p id="room-connection" class="room-status network-notice warning" role="status" aria-live="polite" hidden></p>
        <div class="room-card" id="room-terminal" role="alert" hidden>
          <h3 id="room-terminal-heading" tabindex="-1"></h3>
          <p id="room-terminal-message" class="muted-note"></p>
          <div class="question-actions"><button id="room-terminal-rejoin" class="primary-btn" type="button" hidden>Rejoin this room</button><button id="room-terminal-back" class="secondary-btn" type="button">Back to SuperQuiz</button></div>
        </div>
        <div class="room-card" id="host-share-card" hidden>
          <div class="room-invite-header"><strong>Invite players</strong><span id="room-code-display" class="room-code-pill" aria-label="Room code"></span></div>
          <ol class="room-guide"><li>Everyone connects to the same Wi-Fi network.</li><li>Copy the link to your group, or read out the code.</li><li>Once everybody appears in the lobby, start the game.</li></ol>
          <div id="nearby-host" class="open-rooms lan-players">
            <span class="control-label" id="nearby-host-heading">Players on your LAN (0)</span>
            <div id="nearby-host-list" role="list"></div>
            <p class="muted-note nearby-empty" id="nearby-host-empty">No one else detected yet. Ask them to open SuperQuiz on this Wi-Fi (scan the QR code or use the link) and set a profile name.</p>
          </div>
          <div id="room-qr" class="room-qr" hidden aria-label="Scan to join"></div>
          <div class="join-link"><input id="room-join-url" aria-label="Wi-Fi join address" readonly placeholder="LAN address not available"><button id="copy-room-link" class="secondary-btn" type="button">Copy link</button><button id="share-room-link" class="secondary-btn" type="button" hidden>Share</button></div>
          <p id="room-network-note" class="room-status network-notice" role="status"></p>
          <div id="room-network-override" class="network-override" hidden>
            <label class="control" for="room-manual-ip"><span class="control-label">Another local Wi-Fi IPv4 address? (optional)</span><input id="room-manual-ip" inputmode="decimal" autocomplete="off" spellcheck="false" placeholder="192.168.1.40"></label>
            <button id="apply-room-ip" class="secondary-btn" type="button">Use this address</button>
          </div>
          <p class="room-status" id="room-ready-summary">The host is ready. Waiting for guests.</p>
          <button id="start-room" class="primary-btn" type="button">Start game</button>
          <details class="room-join-help">
            <summary>Guests cannot join? LAN checklist</summary>
            <ol><li>Open SuperQuiz on the guest phone using the full invite link, not just the six-character code.</li><li>Make sure the host and guest are on the same private Wi-Fi, not separate guest networks or a VPN.</li><li>Allow inbound TCP on the SuperQuiz port (usually 8070) in the host firewall.</li><li>Check the host's current Wi-Fi IPv4 address and use the manual address field above if needed.</li></ol>
            <small>A working link on the host itself does not prove the guest device can connect.</small>
          </details>
        </div>
        <div id="room-ready-card" class="room-ready-card" hidden>
          <div><strong id="room-ready-heading">Ready when you are</strong><small id="room-ready-description">Mark yourself ready so the host knows you have joined.</small></div>
          <button id="room-ready-toggle" class="primary-btn" type="button">I'm ready</button>
          <button id="room-leave" class="secondary-btn" type="button">Leave room</button>
          <div id="nearby-guest" class="open-rooms lan-players">
            <span class="control-label" id="nearby-guest-heading">Players on your LAN (0)</span>
            <div id="nearby-guest-list" role="list"></div>
            <p class="muted-note nearby-empty" id="nearby-guest-empty">No one else detected yet. Ask them to open SuperQuiz on this Wi-Fi (scan the QR code or use the link) and set a profile name.</p>
          </div>
        </div>
        <article class="room-question" id="room-question-card" hidden>
          <div class="question-meta"><span id="room-question-meta"></span><span id="room-question-source"></span></div>
          <h2 id="room-question-text"></h2>
          <div class="answer-reveal" id="room-answer-reveal" aria-live="off">
            <span class="answer-eyebrow">✓ Correct answer</span>
            <strong class="answer-value" id="room-correct-answer"></strong>
            <p class="answer-verdict" id="room-answer-verdict"></p>
            <p class="answer-detail" id="room-answer-detail"></p>
            <span class="answer-note" id="room-answer-read-time">Take a moment to read the answer.</span>
            <div class="answer-progress" aria-hidden="true"><span id="room-reveal-progress-fill"></span></div>
          </div>
          <div id="room-answer-options" class="choices"></div>
          <form class="answer-input-row" id="room-short-answer" hidden><input id="room-answer-text" aria-label="Your answer" required maxlength="200" placeholder="Type your answer"><button id="submit-room-answer" class="primary-btn" type="submit">Lock in answer</button></form>
          <p class="room-status" id="room-answer-status"></p>
          <span id="room-reveal-announcement" class="sr-only" role="status" aria-live="polite"></span>
          <div class="question-actions" id="room-host-actions" hidden><button id="reveal-room-answer" class="secondary-btn" type="button">Reveal answer</button><button id="next-room-question" class="primary-btn" type="button">Next question</button></div>
        <div class="question-actions" id="room-end-section" hidden><button id="end-room" class="secondary-btn" type="button">End room</button></div>
        </article>
        <div class="room-roster" id="room-roster"></div>
        <section class="room-review" id="room-review-section" aria-labelledby="room-review-heading" hidden>
          <div class="room-review-bar">
            <h3 id="room-review-heading">Round review</h3>
            <button id="room-review-toggle" class="secondary-btn" type="button" aria-expanded="false" aria-controls="room-review-panel">Review answers</button>
          </div>
          <div id="room-review-panel" hidden>
            <div class="room-review-tools">
              <button id="room-review-missed" class="secondary-btn" type="button" aria-pressed="false" hidden>Missed only</button>
              <button id="room-review-retry" class="secondary-btn" type="button" hidden>Try again</button>
            </div>
            <p id="room-review-status" class="room-status" role="status" aria-live="polite"></p>
            <ol id="room-review-list" class="room-review-list"></ol>
          </div>
        </section>
        <section class="room-replay" id="room-replay-section" aria-label="Play again" hidden>
          <button id="room-replay" class="primary-btn" type="button">Play again</button>
          <p id="room-replay-status" class="room-status" role="status" aria-live="polite"></p>
        </section>
        <p id="room-status" class="room-status" role="status"></p>
      </div>
    </section>


  </main>"""
