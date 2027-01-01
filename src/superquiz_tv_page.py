"""The SuperQuiz TV board: one self-contained lean-back page (#9715).

Opened on a TV browser, or sent there by a SmoothCast Screen's ``board`` order.
It only watches: it knows a room code, polls the read-only board view, and never
holds a player or host secret. No external request; text reaches the page through
``textContent`` only. Sized in viewport units so it fills any screen.
"""
from __future__ import annotations

import html as _html

import superquiz_page_script_a
import superquiz_tv_script

# The quiz page's own dependency-free QR encoder, reused as is.
_QR = superquiz_page_script_a.PART[:superquiz_page_script_a.PART.index('"use strict";')]


def html(version: str) -> str:
    return (_MARKUP.replace("__VERSION__", _html.escape(version))
            .replace("/*QR*/", _QR).replace("/*BOARD*/", superquiz_tv_script.PART))


_MARKUP = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<meta name="theme-color" content="#0E1318">
<meta name="referrer" content="no-referrer">
<title>SuperQuiz on the TV · SmoothCast</title>
<style>
:root{
  --bg:#141A21;--bg-deep:#0E1318;--card:#202830;--card-2:#28323C;--line:#33404C;
  --text:#F4F7FB;--muted:#BEC9D3;--dim:#8796A4;
  --accent:#32CFDB;--blue:#42A6FF;--ok:#7EE0A2;--bad:#FFB4A9;--warn:#F5C451;--on-accent:#102128;
  --a:#32CFDB;--b:#42A6FF;--c:#F5C451;--d:#7EE0A2;
  --u:1vw;
  --font:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
}
@supports (width:min(1vw,1vh)){:root{--u:min(1vw,1.78vh)}}
*{box-sizing:border-box}
html,body{height:100%;margin:0}
body{background:radial-gradient(120% 90% at 50% -10%,#1B2530 0%,var(--bg) 45%,var(--bg-deep) 100%);color:var(--text);
  font:calc(var(--u)*1.7)/1.3 var(--font);overflow:hidden;-webkit-font-smoothing:antialiased}
[hidden]{display:none!important}
button,input{font:inherit;color:inherit}
.frame{position:fixed;top:0;right:0;bottom:0;left:0;display:grid;grid-template-rows:auto 1fr auto;padding:calc(var(--u)*2.2) calc(var(--u)*3.2);gap:calc(var(--u)*1.6)}
.top{display:flex;align-items:center;gap:calc(var(--u)*1.6)}
.brand{font-weight:900;letter-spacing:-.02em;font-size:calc(var(--u)*2.6)}
.brand b{color:var(--accent)}
.chip{padding:calc(var(--u)*.5) calc(var(--u)*1.3);border-radius:999px;background:var(--card);border:1px solid var(--line);color:var(--muted);font-weight:700;white-space:nowrap}
.chip strong{color:var(--text);letter-spacing:.12em}
.grow{flex:1}
.stage{min-height:0;display:grid;place-items:center}
.bottom{display:flex;align-items:center;gap:calc(var(--u)*1.2);min-height:calc(var(--u)*5.4);overflow:hidden}
.note{color:var(--dim);font-size:calc(var(--u)*1.35)}
.btn{border:1px solid var(--line);background:var(--card);border-radius:calc(var(--u)*1.2);padding:calc(var(--u)*.8) calc(var(--u)*1.8);font-weight:800;cursor:pointer}
.btn.primary{background:var(--accent);color:var(--on-accent);border-color:transparent}
.btn:focus-visible,input:focus-visible{outline:calc(var(--u)*.4) solid var(--warn);outline-offset:calc(var(--u)*.3)}

/* enter a code */
.enter{display:grid;gap:calc(var(--u)*2);justify-items:center;text-align:center}
.enter h1{font-size:calc(var(--u)*5.4);margin:0;letter-spacing:-.03em}
.enter p{color:var(--muted);margin:0;max-width:60ch}
.enter input{width:calc(var(--u)*42);text-align:center;font-size:calc(var(--u)*6);font-weight:900;letter-spacing:.22em;text-transform:uppercase;
  background:var(--bg-deep);border:calc(var(--u)*.3) solid var(--line);border-radius:calc(var(--u)*1.6);padding:calc(var(--u)*1.2)}
.rooms{display:flex;flex-wrap:wrap;gap:calc(var(--u)*1.2);justify-content:center;max-width:calc(var(--u)*90)}
.error{color:var(--bad);min-height:1.3em;font-weight:700}

/* lobby */
.lobby{display:grid;grid-template-columns:auto minmax(0,1fr);gap:calc(var(--u)*5);align-items:center;width:100%}
.join{display:grid;gap:calc(var(--u)*1.6);justify-items:center;text-align:center}
.qr{width:calc(var(--u)*24);height:calc(var(--u)*24);background:#fff;border-radius:calc(var(--u)*2);padding:calc(var(--u)*1.2)}
.qr svg{width:100%;height:100%;display:block}
.code{font-size:calc(var(--u)*6.4);font-weight:900;letter-spacing:.12em;line-height:1;color:var(--accent)}
.how{color:var(--muted);max-width:34ch}
.seats h2{font-size:calc(var(--u)*3.4);margin:0 0 calc(var(--u)*1.6)}
.seat-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:calc(var(--u)*1.2)}
.seat-grid.many{grid-template-columns:repeat(3,minmax(0,1fr))}
.seat{display:flex;align-items:center;gap:calc(var(--u)*1);padding:calc(var(--u)*1) calc(var(--u)*1.4);border-radius:calc(var(--u)*1.4);background:var(--card);border:1px solid var(--line);
  font-weight:800;font-size:calc(var(--u)*2.1);animation:pop .45s cubic-bezier(.2,1.4,.4,1) both;min-width:0}
.seat span.name{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.seat.ready{border-color:var(--ok)}
.dot{width:calc(var(--u)*1.2);height:calc(var(--u)*1.2);border-radius:50%;background:var(--dim);flex:none}
.seat.ready .dot{background:var(--ok)}
.avatar{width:calc(var(--u)*3.6);height:calc(var(--u)*3.6);border-radius:50%;display:grid;place-items:center;font-weight:900;color:var(--on-accent);flex:none}

/* a question */
.play{display:grid;grid-template-columns:minmax(0,1fr) auto;grid-template-rows:auto minmax(min-content,1fr) minmax(0,auto);gap:calc(var(--u)*1.8) calc(var(--u)*2.4);place-self:stretch;min-height:0}
.play>.qhead{grid-column:1/-1}
.play>.tiles,.play>.under{grid-column:1/-1}
.play.has-board>.tiles,.play.has-board>.under{grid-column:1}
.play>.board{grid-column:2;grid-row:2/4}
.qhead{display:grid;grid-template-columns:1fr auto;gap:calc(var(--u)*3);align-items:center}
.eyebrow{color:var(--accent);font-weight:800;text-transform:uppercase;letter-spacing:.14em;font-size:calc(var(--u)*1.5)}
.qtext{font-size:calc(var(--u)*4.6);font-weight:850;line-height:1.14;letter-spacing:-.02em;margin:calc(var(--u)*.6) 0 0;text-wrap:balance}
.qtext.mid-length{font-size:calc(var(--u)*3.8)}
.qtext.long{font-size:calc(var(--u)*3)}
.ring{position:relative;width:calc(var(--u)*15);height:calc(var(--u)*15);flex:none}
.ring svg{width:100%;height:100%;transform:rotate(-90deg)}
.ring circle{fill:none;stroke-width:6}
.ring .track{stroke:var(--card-2)}
.ring .fill{stroke:var(--accent);stroke-linecap:round;transition:stroke .3s}
.ring.low .fill{stroke:var(--bad)}
.ring b{position:absolute;top:0;right:0;bottom:0;left:0;display:grid;place-items:center;font-size:calc(var(--u)*6);font-weight:900}
.ring.low b{color:var(--bad);animation:beat 1s infinite}
.tiles{display:grid;grid-template-columns:1fr 1fr;grid-auto-rows:minmax(min-content,1fr);gap:calc(var(--u)*1.4);min-height:0;height:100%}
.tiles.typed{grid-template-columns:1fr}
.tile{display:flex;align-items:center;gap:calc(var(--u)*1.6);padding:calc(var(--u)*1.8) calc(var(--u)*2.2);border-radius:calc(var(--u)*1.8);
  font-size:calc(var(--u)*3.1);font-weight:850;color:var(--on-accent);min-height:0;max-height:calc(var(--u)*16);height:100%;align-self:center;overflow:hidden;transition:opacity .4s,transform .4s,filter .4s;animation:rise .5s both}
.tile:nth-child(1){background:var(--a)}.tile:nth-child(2){background:var(--b);animation-delay:.06s}
.tile:nth-child(3){background:var(--c);animation-delay:.12s}.tile:nth-child(4){background:var(--d);animation-delay:.18s}
.tile .shape{width:calc(var(--u)*4.4);height:calc(var(--u)*4.4);flex:none;fill:var(--on-accent);opacity:.82}
.tile{position:relative}
.tile .share{position:absolute;left:0;bottom:0;height:calc(var(--u)*.7);width:0;background:rgba(16,33,40,.5);transition:width .8s ease-out}
.tile .label{display:grid;gap:calc(var(--u)*.3);min-width:0;line-height:1.12}
.tile .who{font-size:calc(var(--u)*1.6);font-weight:800;opacity:.85;min-height:1.1em;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tile .who:empty{display:none}
.tile.wordy{font-size:calc(var(--u)*2.4)}
.has-board .tile{font-size:calc(var(--u)*2.6)}
.has-board .tile.wordy{font-size:calc(var(--u)*1.9)}
/* the standings take the room at a reveal: the answers stay whole, the rows under them give way */
.has-board .tile{gap:calc(var(--u)*1);padding:calc(var(--u)*.8) calc(var(--u)*1.4)}
.has-board .tile .shape{width:calc(var(--u)*3);height:calc(var(--u)*3)}
.has-board .under{gap:calc(var(--u)*1);align-items:start;overflow:hidden}
.has-board .pill{font-size:calc(var(--u)*1.4);padding:calc(var(--u)*.2) calc(var(--u)*1)}
.has-board .explain{font-size:calc(var(--u)*1.6)}
.has-board .callout{font-size:calc(var(--u)*1.9)}
.tile.typed{background:var(--card);color:var(--text);border:1px solid var(--line)}
.revealed .tile:not(.right){opacity:.28;filter:saturate(.4)}
.revealed .tile.right{transform:scale(1.02);box-shadow:0 0 0 calc(var(--u)*.5) var(--text),0 0 calc(var(--u)*5) rgba(126,224,162,.55)}
.under{display:grid;grid-template-columns:1fr auto;gap:calc(var(--u)*2);align-items:end;min-height:calc(var(--u)*7)}
.answered{display:flex;flex-wrap:wrap;gap:calc(var(--u)*.8)}
.pill{display:flex;align-items:center;gap:calc(var(--u)*.7);padding:calc(var(--u)*.5) calc(var(--u)*1.2);border-radius:999px;background:var(--card);border:1px solid var(--line);font-weight:800;color:var(--dim)}
.pill.in{color:var(--text);border-color:var(--accent)}
.pill.good{color:var(--on-accent);background:var(--ok);border-color:transparent}
.pill.miss{color:var(--bad)}
.pill .plus{font-weight:900}
.callout{font-size:calc(var(--u)*2.2);font-weight:850;color:var(--warn);text-align:right;animation:pop .5s both}
.explain{color:var(--muted);font-size:calc(var(--u)*1.9);grid-column:1/-1;margin:0}

.eyebrow.gold{color:var(--warn)}
.intro{display:grid;gap:calc(var(--u)*1.2);justify-items:center;text-align:center;animation:pop .45s both}
.intro h1{font-size:calc(var(--u)*8);margin:0;letter-spacing:-.03em;line-height:1}
.intro p{color:var(--muted);font-size:calc(var(--u)*2.6);margin:0}
.intro .eyebrow{font-size:calc(var(--u)*2.2)}
.intro.finale h1{color:var(--warn)}.intro.finale .eyebrow{color:var(--warn)}

/* standings */
.board{contain:size;width:calc(var(--u)*30);display:grid;gap:calc(var(--u)*.8);align-content:start;min-height:0;overflow:hidden}
.board h2{margin:0;font-size:calc(var(--u)*1.5);color:var(--dim);text-transform:uppercase;letter-spacing:.14em}
.rank{display:grid;grid-template-columns:auto 1fr auto auto;gap:calc(var(--u)*1);align-items:center;padding:calc(var(--u)*.8) calc(var(--u)*1.2);border-radius:calc(var(--u)*1.2);
  background:var(--card);border:1px solid var(--line);font-weight:800;animation:slide .45s both}
.rank span:nth-child(2){overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.rank .n{color:var(--dim);width:calc(var(--u)*2.4)}
.rank .move.up{color:var(--ok)}.rank .move.down{color:var(--bad)}
.rank .pts{font-variant-numeric:tabular-nums}

/* podium */
.final{display:grid;gap:calc(var(--u)*1.8);justify-items:center;width:100%}
.final h1{font-size:calc(var(--u)*4.2);margin:0}
.podium{display:flex;align-items:flex-end;gap:calc(var(--u)*2);height:calc(var(--u)*23)}
.step{width:calc(var(--u)*24);display:grid;justify-items:center;gap:calc(var(--u)*.8);text-align:center}
.step .who{font-size:calc(var(--u)*2.8);font-weight:900;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:100%}
.step .pts{color:var(--muted);font-weight:800}
.block{width:100%;border-radius:calc(var(--u)*1.6) calc(var(--u)*1.6) 0 0;display:grid;place-items:center;font-size:calc(var(--u)*6);font-weight:900;color:var(--on-accent);
  transform-origin:bottom;animation:grow .8s cubic-bezier(.2,1.2,.4,1) both}
.p1 .block{height:calc(var(--u)*14);background:var(--warn)}.p2 .block{height:calc(var(--u)*10);background:var(--muted);animation-delay:.25s}
.p3 .block{height:calc(var(--u)*7);background:var(--bad);animation-delay:.45s}
.awards{display:flex;gap:calc(var(--u)*1.4);flex-wrap:wrap;justify-content:center}
.award{padding:calc(var(--u)*1) calc(var(--u)*1.8);border-radius:calc(var(--u)*1.4);background:var(--card);border:1px solid var(--line);text-align:center;animation:pop .5s both}
.award b{display:block;color:var(--warn);font-size:calc(var(--u)*2)}
.award span{display:block;font-weight:900;font-size:calc(var(--u)*2.4)}
.award small{color:var(--dim)}

/* reactions and confetti */
.float{position:fixed;bottom:calc(var(--u)*6);font-size:calc(var(--u)*5.5);pointer-events:none;animation:floatUp 3.2s ease-out forwards;display:grid;justify-items:center}
.float small{font-size:calc(var(--u)*1.4);font-weight:800;color:var(--muted);background:rgba(14,19,24,.8);border-radius:999px;padding:0 calc(var(--u)*.8)}
canvas#confetti{position:fixed;top:0;right:0;bottom:0;left:0;pointer-events:none}

@keyframes pop{from{transform:scale(.6);opacity:0}to{transform:scale(1);opacity:1}}
@keyframes rise{from{transform:translateY(calc(var(--u)*3));opacity:0}to{transform:none;opacity:1}}
@keyframes slide{from{transform:translateX(calc(var(--u)*4));opacity:0}to{transform:none;opacity:1}}
@keyframes grow{from{transform:scaleY(0)}to{transform:scaleY(1)}}
@keyframes beat{50%{transform:scale(1.12)}}
@keyframes floatUp{0%{transform:translateY(0) scale(.6);opacity:0}12%{opacity:1;transform:translateY(-8vh) scale(1.1)}100%{transform:translateY(-78vh) scale(1);opacity:0}}
@media (prefers-reduced-motion:reduce){*{animation-duration:.01s!important;animation-iteration-count:1!important;transition:none!important}.float{display:none}}
@media (max-aspect-ratio:1/1){.lobby{grid-template-columns:1fr}.tiles{grid-template-columns:1fr}.play{grid-template-columns:minmax(0,1fr)}.play.has-board>.tiles,.play.has-board>.under{grid-column:1/-1}.board{display:none}.seat-grid{grid-template-columns:repeat(2,minmax(0,1fr))}}
</style>
</head>
<body>
<div class="frame">
  <header class="top">
    <div class="brand">Super<b>Quiz</b></div>
    <span class="chip" id="roomChip" hidden>Room <strong id="roomCode" translate="no"></strong></span>
    <span class="chip" id="progress" hidden></span>
    <span class="grow"></span>
    <button class="btn" type="button" id="sound" aria-pressed="false" title="Sound on this screen. Press S or OK on a remote.">Sound off</button>
    <button class="btn" type="button" id="leave" hidden>Change room</button>
    <button class="btn" type="button" id="back" hidden>Back to the SmoothCast screen</button>
  </header>
  <main class="stage" id="stage" aria-live="polite"></main>
  <footer class="bottom"><span class="note" id="note">SmoothCast SuperQuiz __VERSION__</span></footer>
</div>
<canvas id="confetti" hidden></canvas>
<script>
/*QR*/
/*BOARD*/
</script>
</body>
</html>
"""
