"""SuperQuiz page: style and markup (#9458). One slice of ``superquiz_page.HTML``; split only to keep modules small.

Written for SmoothCast; self-contained, no external request.
"""
from __future__ import annotations

PART = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<meta name="theme-color" content="#141A21">
<meta name="referrer" content="no-referrer">
<title>SuperQuiz · SmoothCast</title>
<style>
:root{
  --bg:#141A21;--bg-deep:#0E1318;--card:#202830;--card-2:#28323C;--line:#33404C;--line-2:#42505E;
  --text:#F4F7FB;--muted:#BEC9D3;--dim:#8796A4;
  --accent:#32CFDB;--blue:#42A6FF;--ok:#7EE0A2;--bad:#FFB4A9;--warn:#F5C451;--on-accent:#102128;
  --a:#32CFDB;--b:#42A6FF;--c:#F5C451;--d:#7EE0A2;
  --r:18px;--r-sm:12px;--shadow:0 18px 50px rgba(0,0,0,.38);
  --font:system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif;
  --pad:clamp(14px,4vw,24px);
}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;min-height:100vh;min-height:100dvh;background:var(--bg-deep);color:var(--text);font:16px/1.45 var(--font);
  overflow-x:hidden;-webkit-tap-highlight-color:transparent}
[hidden]{display:none!important}
button,input,select{font:inherit;color:inherit}
button{cursor:pointer;border:0;background:none;padding:0}
a{color:var(--accent)}
:focus-visible{outline:3px solid var(--blue);outline-offset:2px;border-radius:8px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}

/* ---------- backdrop: SmoothCast's cast arcs, slowly breathing ---------- */
.sky{position:fixed;inset:0;z-index:0;pointer-events:none;overflow:hidden;
  background:radial-gradient(1200px 700px at 85% -10%,rgba(66,166,255,.16),transparent 60%),
             radial-gradient(900px 600px at -10% 110%,rgba(50,207,219,.18),transparent 60%),
             linear-gradient(180deg,var(--bg) 0%,var(--bg-deep) 100%)}
.sky svg{position:absolute;left:-6vmin;bottom:-6vmin;width:min(110vmin,900px);height:auto;opacity:.5}
.sky .arc{fill:none;stroke:var(--accent);stroke-linecap:round;transform-origin:0 100%;animation:arc 7s ease-in-out infinite}
.sky .arc:nth-child(2){animation-delay:.5s;stroke:#3bbfe6}.sky .arc:nth-child(3){animation-delay:1s;stroke:var(--blue)}
.sky .arc:nth-child(4){animation-delay:1.5s;stroke:var(--blue)}.sky .arc:nth-child(5){animation-delay:2s;stroke:#5b8cff}
@keyframes arc{0%,100%{opacity:.10}50%{opacity:.34}}
.sky .glyph{position:absolute;font-weight:900;color:var(--accent);opacity:.07;user-select:none;animation:drift 18s ease-in-out infinite}
@keyframes drift{0%,100%{transform:translateY(0) rotate(var(--rot,8deg))}50%{transform:translateY(-22px) rotate(calc(var(--rot,8deg) + 6deg))}}

/* ---------- frame ---------- */
.app{position:relative;z-index:1;max-width:760px;margin:0 auto;padding:calc(env(safe-area-inset-top) + 10px) var(--pad) calc(env(safe-area-inset-bottom) + 28px);
  min-height:100dvh;display:flex;flex-direction:column}
.top{display:flex;align-items:center;gap:10px;min-height:48px}
.brand{display:flex;align-items:center;gap:10px;font-weight:800;letter-spacing:-.02em;font-size:1.15rem;margin-right:auto;
  background:none;border:0;color:var(--text)}
.brand .q{display:grid;place-items:center;width:34px;height:34px;border-radius:11px;background:linear-gradient(135deg,var(--accent),var(--blue));
  color:var(--on-accent);font-weight:900;font-size:1.2rem;box-shadow:0 6px 18px rgba(50,207,219,.35)}
.brand em{font-style:normal;background:linear-gradient(90deg,var(--accent),var(--blue));-webkit-background-clip:text;background-clip:text;color:transparent}
.icon-btn{display:grid;place-items:center;width:42px;height:42px;border-radius:13px;background:rgba(32,40,48,.8);border:1px solid var(--line);
  color:var(--muted);text-decoration:none;font-size:1.1rem;transition:transform .15s,border-color .15s,color .15s}
.icon-btn:hover{border-color:var(--accent);color:var(--text);transform:translateY(-1px)}
.live{display:inline-flex;align-items:center;gap:8px;padding:8px 12px;border-radius:999px;background:rgba(32,40,48,.8);border:1px solid var(--line);
  color:var(--muted);font-size:.82rem;font-weight:600;white-space:nowrap}
.live i{width:9px;height:9px;border-radius:50%;background:var(--dim);flex:none}
.live.on i{background:var(--ok);box-shadow:0 0 0 0 rgba(126,224,162,.6);animation:ping 2.2s infinite}
.live.busy i{background:var(--warn)}
@keyframes ping{0%{box-shadow:0 0 0 0 rgba(126,224,162,.55)}80%,100%{box-shadow:0 0 0 9px rgba(126,224,162,0)}}
@media(max-width:480px){.live span{display:none}.live{padding:0;width:42px;height:42px;justify-content:center;border-radius:13px}}

.screen{flex:1;display:flex;flex-direction:column;gap:16px;padding-top:14px;animation:in .32s cubic-bezier(.2,.8,.2,1)}
@keyframes in{from{opacity:0;transform:translateY(14px)}to{opacity:1;transform:none}}
h1,h2,h3,p{margin:0}
.eyebrow{font-size:.74rem;font-weight:800;letter-spacing:.14em;text-transform:uppercase;color:var(--accent)}
.muted{color:var(--muted)}.dim{color:var(--dim)}.small{font-size:.86rem}
.card{background:linear-gradient(180deg,rgba(40,50,60,.92),rgba(32,40,48,.92));border:1px solid var(--line);border-radius:var(--r);
  padding:18px;box-shadow:var(--shadow);backdrop-filter:blur(8px)}
.row{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.grow{flex:1;min-width:0}
.stack{display:flex;flex-direction:column;gap:12px}

/* ---------- buttons, chips, fields ---------- */
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;min-height:50px;padding:0 20px;border-radius:14px;font-weight:800;
  background:var(--card-2);border:1px solid var(--line-2);color:var(--text);transition:transform .12s,filter .15s,border-color .15s;text-decoration:none}
.btn:hover{border-color:var(--accent)}
.btn:active{transform:scale(.97)}
.btn.primary{background:linear-gradient(135deg,var(--accent),var(--blue));color:var(--on-accent);border-color:transparent;box-shadow:0 10px 26px rgba(50,207,219,.28)}
.btn.primary:hover{filter:brightness(1.08)}
.btn.ghost{background:transparent}
.btn.danger{color:var(--bad);border-color:rgba(255,180,169,.4)}
.btn.small{min-height:40px;padding:0 14px;border-radius:12px;font-size:.9rem}
.btn.wide{width:100%}
.btn[disabled]{opacity:.45;cursor:not-allowed;transform:none;filter:none}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chip{min-height:44px;min-width:44px;justify-content:center;padding:0 14px;border-radius:999px;background:var(--card);border:1px solid var(--line);color:var(--muted);font-weight:700;font-size:.9rem;
  display:inline-flex;align-items:center;gap:6px;transition:all .15s}
.chip:hover{border-color:var(--line-2);color:var(--text)}
.chip[aria-pressed="true"],.chip[aria-checked="true"]{background:rgba(50,207,219,.16);border-color:var(--accent);color:var(--text)}
.field{display:flex;flex-direction:column;gap:6px}
.field>span{font-size:.78rem;font-weight:800;letter-spacing:.08em;text-transform:uppercase;color:var(--dim)}
.input{min-height:50px;padding:0 14px;border-radius:14px;background:var(--bg);border:1px solid var(--line-2);color:var(--text);width:100%}
.input:focus{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px rgba(50,207,219,.2)}
.input.code{font-size:1.6rem;font-weight:900;letter-spacing:.3em;text-align:center;text-transform:uppercase;min-height:62px}
.switch{display:flex;align-items:center;justify-content:space-between;gap:14px;min-height:50px;width:100%;text-align:left}
.switch b{font-weight:700}.switch small{display:block;color:var(--dim);font-weight:500}
.switch .knob{flex:none;width:50px;height:30px;border-radius:999px;background:var(--line);position:relative;transition:background .2s}
.switch .knob::after{content:"";position:absolute;top:3px;left:3px;width:24px;height:24px;border-radius:50%;background:var(--text);transition:transform .2s}
.switch[aria-checked="true"] .knob{background:var(--accent)}
.switch[aria-checked="true"] .knob::after{transform:translateX(20px);background:var(--on-accent)}

/* ---------- home ---------- */
.hero{padding:10px 0 2px}
.hero h1{font-size:clamp(2.4rem,11vw,4.2rem);line-height:.95;letter-spacing:-.045em;font-weight:900}
.hero h1 em{font-style:normal;background:linear-gradient(90deg,var(--accent),var(--blue) 70%);-webkit-background-clip:text;background-clip:text;color:transparent}
.hero h1 .mark{display:inline-block;color:var(--warn);animation:wob 3.2s ease-in-out infinite;transform-origin:50% 80%}
@keyframes wob{0%,100%{transform:rotate(-7deg)}50%{transform:rotate(9deg) translateY(-3px)}}
.hero p{margin-top:10px;color:var(--muted);max-width:34ch}
.who{display:flex;align-items:center;gap:10px;padding:8px 14px 8px 8px;border-radius:999px;background:rgba(32,40,48,.85);border:1px solid var(--line);align-self:flex-start;font-weight:700}
.avatar{display:grid;place-items:center;width:34px;height:34px;border-radius:50%;font-weight:900;color:var(--on-accent);flex:none;font-size:.95rem}
.modes{display:grid;gap:12px;grid-template-columns:1fr}
@media(min-width:620px){.modes{grid-template-columns:repeat(3,1fr)}}
.mode{position:relative;overflow:hidden;text-align:left;padding:18px;border-radius:var(--r);border:1px solid var(--line);
  background:linear-gradient(160deg,var(--card-2),var(--card));display:flex;flex-direction:column;gap:6px;min-height:132px;transition:transform .16s,border-color .16s,box-shadow .16s}
.mode:hover{transform:translateY(-3px);border-color:var(--tone);box-shadow:0 16px 40px rgba(0,0,0,.4)}
.mode::after{content:"";position:absolute;right:-34px;top:-34px;width:120px;height:120px;border-radius:50%;background:var(--tone);opacity:.14}
.mode .emoji{font-size:1.9rem;line-height:1}
.mode b{font-size:1.2rem;letter-spacing:-.02em}
.mode span{color:var(--muted);font-size:.9rem}
.mode .go{margin-top:auto;color:var(--tone);font-weight:800;font-size:.85rem}
@media(max-width:619px){.mode{min-height:0;padding:14px 16px;display:grid;grid-template-columns:46px 1fr;column-gap:12px;row-gap:2px}.mode .emoji{grid-row:1/4;align-self:center}.mode .go{margin-top:4px}}
.daily{display:flex;align-items:center;gap:14px;text-align:left;width:100%;padding:16px 18px;border-radius:var(--r);
  border:1px solid rgba(245,196,81,.45);background:linear-gradient(135deg,rgba(245,196,81,.16),rgba(32,40,48,.9) 55%);transition:transform .16s}
.daily:hover{transform:translateY(-2px)}
.daily .cal{flex:none;width:54px;height:58px;border-radius:14px;background:var(--warn);color:var(--on-accent);display:grid;place-items:center;font-weight:900;line-height:1}
.daily .cal small{font-size:.62rem;letter-spacing:.12em}.daily .cal b{font-size:1.4rem}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:8px}
.stat{padding:12px 8px;border-radius:14px;background:rgba(32,40,48,.7);border:1px solid var(--line);text-align:center}
.stat b{display:block;font-size:1.3rem;font-weight:900;letter-spacing:-.02em}
.stat span{font-size:.7rem;color:var(--dim);font-weight:700;letter-spacing:.06em;text-transform:uppercase}
.foot{margin-top:auto;padding-top:18px;text-align:center;color:var(--dim);font-size:.8rem}

/* ---------- play ---------- */
.hud{display:flex;flex-wrap:wrap;align-items:center;gap:12px}
.bar{flex:1;height:8px;border-radius:999px;background:var(--line);overflow:hidden}
.bar i{display:block;height:100%;width:0;border-radius:inherit;background:linear-gradient(90deg,var(--accent),var(--blue));transition:width .45s cubic-bezier(.2,.8,.2,1)}
.pill{display:inline-flex;align-items:center;gap:6px;padding:6px 12px;border-radius:999px;background:var(--card);border:1px solid var(--line);font-weight:800;font-size:.9rem;white-space:nowrap}
.pill.hot{border-color:var(--warn);color:var(--warn)}
.pill.pop{animation:pop .4s}
@keyframes pop{40%{transform:scale(1.22)}}
.turn{display:flex;align-items:center;gap:10px;font-weight:800}
.scores{display:flex;gap:8px;overflow-x:auto;padding-bottom:2px;scrollbar-width:none}
.scores::-webkit-scrollbar{display:none}
.score-chip{flex:none;display:flex;align-items:center;gap:8px;padding:6px 12px 6px 6px;border-radius:999px;background:var(--card);border:1px solid var(--line);font-weight:700;font-size:.88rem}
.score-chip.me{border-color:var(--accent);background:rgba(50,207,219,.12)}
.score-chip .avatar{width:26px;height:26px;font-size:.75rem}
.score-chip .tick{color:var(--ok)}
.score-chip .plus{color:var(--ok);font-weight:900;animation:rise .9s both}
@keyframes rise{from{opacity:0;transform:translateY(8px)}30%{opacity:1}to{opacity:1;transform:none}}
.qcard{position:relative;padding:22px 20px 20px;border-radius:22px;background:linear-gradient(180deg,rgba(40,50,60,.96),rgba(32,40,48,.96));border:1px solid var(--line);box-shadow:var(--shadow)}
.qmeta{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-bottom:12px;padding-right:64px;min-height:28px}
.tag{font-size:.72rem;font-weight:800;letter-spacing:.08em;text-transform:uppercase;padding:4px 10px;border-radius:999px;background:rgba(50,207,219,.14);color:var(--accent)}
.tag.easy{background:rgba(126,224,162,.14);color:var(--ok)}.tag.medium{background:rgba(245,196,81,.14);color:var(--warn)}.tag.hard{background:rgba(255,180,169,.14);color:var(--bad)}
.tag.src{background:rgba(190,201,211,.1);color:var(--muted)}
.qtext{font-size:clamp(1.25rem,4.6vw,1.75rem);line-height:1.25;font-weight:800;letter-spacing:-.02em;overflow-wrap:anywhere}
.ring{position:absolute;right:14px;top:12px;width:58px;height:58px}
.ring svg{width:100%;height:100%;transform:rotate(-90deg)}
.ring circle{fill:none;stroke-width:5}
.ring .track{stroke:var(--line)}
.ring .fill{stroke:var(--accent);stroke-linecap:round;transition:stroke-dashoffset .25s linear,stroke .3s}
.ring b{position:absolute;inset:0;display:grid;place-items:center;font-weight:900;font-size:1.05rem}
.ring.low .fill{stroke:var(--bad)}.ring.low b{color:var(--bad);animation:pop .5s infinite}
.answers{display:grid;gap:10px;grid-template-columns:1fr}
@media(min-width:620px){.answers.grid{grid-template-columns:1fr 1fr}}
.ans{display:flex;align-items:center;gap:12px;min-height:60px;padding:10px 14px 10px 10px;border-radius:16px;text-align:left;font-weight:700;font-size:1.02rem;
  background:var(--card);border:2px solid var(--line);transition:transform .12s,border-color .15s,background .2s,opacity .3s;overflow-wrap:anywhere}
.ans .key{flex:none;display:grid;place-items:center;width:38px;height:38px;border-radius:12px;background:var(--tone);color:var(--on-accent);font-weight:900}
.ans:nth-child(1){--tone:var(--a)}.ans:nth-child(2){--tone:var(--b)}.ans:nth-child(3){--tone:var(--c)}.ans:nth-child(4){--tone:var(--d)}.ans:nth-child(n+5){--tone:var(--muted)}
.ans:not([disabled]):hover{border-color:var(--tone);transform:translateY(-2px)}
.ans:not([disabled]):active{transform:scale(.98)}
.ans[disabled]{cursor:default}
.ans.picked{border-color:var(--tone);background:rgba(66,166,255,.12)}
.ans.right{border-color:var(--ok);background:rgba(126,224,162,.16);animation:yes .5s}
.ans.right .key{background:var(--ok)}
.ans.wrong{border-color:var(--bad);background:rgba(255,180,169,.12);animation:no .4s}
.ans.wrong .key{background:var(--bad)}
.ans.gone{opacity:.28;border-style:dashed}
.ans .who-picked{margin-left:auto;display:flex;gap:2px}
.ans .who-picked .avatar{width:22px;height:22px;font-size:.62rem;margin-left:-6px;border:2px solid var(--card)}
@keyframes yes{30%{transform:scale(1.035)}}
@keyframes no{20%{transform:translateX(-7px)}40%{transform:translateX(7px)}60%{transform:translateX(-4px)}80%{transform:translateX(4px)}}
.typed{display:flex;gap:10px}
.fb{border-radius:16px;padding:14px 16px;border:1px solid var(--line);background:var(--card);animation:in .25s}
.fb.good{border-color:rgba(126,224,162,.5);background:rgba(126,224,162,.1)}
.fb.poor{border-color:rgba(255,180,169,.5);background:rgba(255,180,169,.08)}
.fb b{display:block;font-size:1.05rem}
.fb .pts{float:right;font-weight:900;color:var(--ok)}
.lifelines{display:flex;gap:8px;flex-wrap:wrap}
.life{min-height:42px;padding:0 14px;border-radius:12px;border:1px dashed var(--line-2);color:var(--muted);font-weight:800;font-size:.88rem;display:inline-flex;gap:6px;align-items:center}
.life:not([disabled]):hover{border-color:var(--warn);color:var(--warn)}
.life[disabled]{opacity:.35;text-decoration:line-through;cursor:default}
.actions{display:flex;flex-wrap:wrap;gap:10px;margin-top:auto;position:sticky;bottom:0;z-index:2;padding:14px 0 calc(env(safe-area-inset-bottom) + 6px);background:linear-gradient(180deg,transparent,var(--bg-deep) 45%)}
.actions .btn{flex:1;padding:0 10px;white-space:nowrap}
.sheet>.btn.primary:last-child{position:sticky;bottom:0;box-shadow:0 -14px 18px var(--card),0 10px 0 var(--card)}

/* ---------- results ---------- */
.result{text-align:center;padding:26px 18px}
.result .big{font-size:clamp(3.2rem,16vw,5.4rem);font-weight:900;letter-spacing:-.05em;line-height:1;
  background:linear-gradient(90deg,var(--accent),var(--blue));-webkit-background-clip:text;background-clip:text;color:transparent}
.badge{display:inline-flex;gap:6px;align-items:center;padding:6px 12px;border-radius:999px;background:rgba(245,196,81,.16);color:var(--warn);font-weight:800;font-size:.85rem}
.podium{display:flex;align-items:flex-end;justify-content:center;gap:10px;min-height:190px}
.step{flex:1;max-width:150px;display:flex;flex-direction:column;align-items:center;gap:6px;font-weight:800;text-align:center;min-width:0}
.step .avatar{width:46px;height:46px;font-size:1.1rem}
.step .name{max-width:100%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.step .block{width:100%;border-radius:14px 14px 4px 4px;display:grid;place-items:center;font-weight:900;font-size:1.4rem;color:var(--on-accent);animation:grow .7s cubic-bezier(.2,.8,.2,1) both;transform-origin:bottom}
.step.p1 .block{height:104px;background:linear-gradient(180deg,var(--warn),#d9a93a)}
.step.p2 .block{height:74px;background:linear-gradient(180deg,#cfd8e0,#9fb0bf)}
.step.p3 .block{height:52px;background:linear-gradient(180deg,#e0a27a,#b97b54)}
@keyframes grow{from{transform:scaleY(0)}to{transform:scaleY(1)}}
.list{display:flex;flex-direction:column;gap:8px}
.item{display:flex;align-items:center;gap:10px;padding:10px 12px;border-radius:14px;background:rgba(32,40,48,.75);border:1px solid var(--line);min-width:0}
.item .grow{overflow:hidden;text-overflow:ellipsis}
.item .rank{width:24px;text-align:center;font-weight:900;color:var(--dim)}
.item .val{font-weight:900}
.review{padding:12px 14px;border-radius:14px;background:rgba(32,40,48,.75);border:1px solid var(--line);border-left:4px solid var(--line-2)}
.review.good{border-left-color:var(--ok)}.review.poor{border-left-color:var(--bad)}
.review p{font-weight:700}.review small{display:block;color:var(--muted);margin-top:4px;overflow-wrap:anywhere}
details.fold>summary{cursor:pointer;font-weight:800;padding:12px 0;list-style:none;display:flex;align-items:center;gap:8px}
details.fold>summary::before{content:"▸";color:var(--accent);transition:transform .2s}
details.fold[open]>summary::before{transform:rotate(90deg)}
details.fold>summary::-webkit-details-marker{display:none}

/* ---------- party ---------- */
.code-big{font-size:clamp(2.4rem,13vw,4rem);font-weight:900;letter-spacing:.18em;text-align:center;font-variant-numeric:tabular-nums;
  background:linear-gradient(90deg,var(--accent),var(--blue));-webkit-background-clip:text;background-clip:text;color:transparent;user-select:all}
.share{display:grid;gap:14px;align-items:center}
.fb .mine{display:block;margin-top:4px;color:var(--muted)}
.pill.finale{background:var(--warn);color:var(--on-accent);border-color:transparent;font-weight:900}
.reacts{display:flex;justify-content:space-between;gap:4px;margin:6px 0}
.react{flex:1;min-height:44px;border:1px solid var(--line);border-radius:12px;background:var(--card);font-size:1.3rem;cursor:pointer;padding:0}
.react.sent{animation:reactSent .5s}
@keyframes reactSent{30%{transform:translateY(-10px) scale(1.25)}}
.addr{display:block;padding:8px 10px;border-radius:10px;background:var(--bg-deep);border:1px solid var(--line);font-size:.82rem;overflow-wrap:anywhere}
@media(min-width:560px){.share{grid-template-columns:150px 1fr}}
.qr{width:150px;height:150px;border-radius:16px;background:#fff;padding:8px;margin:0 auto}
.qr svg{width:100%;height:100%;display:block}
.dot{width:10px;height:10px;border-radius:50%;background:var(--dim);flex:none}.dot.on{background:var(--ok)}
.banner{display:flex;align-items:center;gap:12px;padding:12px 14px;border-radius:14px;background:rgba(66,166,255,.14);border:1px solid rgba(66,166,255,.5);animation:in .3s}
.banner.warn{background:rgba(245,196,81,.12);border-color:rgba(245,196,81,.5)}
.wait{display:flex;align-items:center;gap:10px;color:var(--muted);font-weight:700}
.wait::before{content:"";width:18px;height:18px;border-radius:50%;border:3px solid var(--line-2);border-top-color:var(--accent);animation:spin 1s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}

/* ---------- sheets, toast, confetti ---------- */
.scrim{position:fixed;inset:0;z-index:20;background:rgba(8,11,14,.66);backdrop-filter:blur(4px);display:flex;align-items:flex-end;justify-content:center;animation:fade .2s}
@keyframes fade{from{opacity:0}}
.sheet{width:min(100%,640px);max-height:92dvh;overflow:auto;background:var(--card);border:1px solid var(--line-2);border-radius:24px 24px 0 0;padding:20px var(--pad) calc(env(safe-area-inset-bottom) + 22px);
  animation:up .3s cubic-bezier(.2,.8,.2,1);display:flex;flex-direction:column;gap:16px}
@media(min-width:700px){.scrim{align-items:center}.sheet{border-radius:24px}}
@keyframes up{from{transform:translateY(40px);opacity:0}}
.sheet h2{font-size:1.4rem;letter-spacing:-.02em}
.toast{position:fixed;left:50%;bottom:calc(env(safe-area-inset-bottom) + 20px);transform:translateX(-50%);z-index:40;max-width:calc(100% - 32px);
  padding:12px 18px;border-radius:14px;background:var(--text);color:var(--on-accent);font-weight:800;box-shadow:var(--shadow);animation:up .25s}
#fx{position:fixed;inset:0;z-index:30;pointer-events:none;width:100%;height:100%}
.srcrow{display:flex;align-items:center;gap:10px;padding:8px 0;border-bottom:1px solid var(--line)}
.srcrow:last-child{border-bottom:0}
.srcrow small{color:var(--dim)}

@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.001s!important;animation-iteration-count:1!important;transition-duration:.001s!important}}
body.calm *,body.calm *::before,body.calm *::after{animation-duration:.001s!important;animation-iteration-count:1!important;transition-duration:.001s!important}
</style>
</head>
<body>
<div class="sky" aria-hidden="true">
  <svg viewBox="0 0 100 100"><g stroke-width="0.7">
    <path class="arc" d="M0 82 A18 18 0 0 1 18 100"/><path class="arc" d="M0 64 A36 36 0 0 1 36 100"/>
    <path class="arc" d="M0 46 A54 54 0 0 1 54 100"/><path class="arc" d="M0 28 A72 72 0 0 1 72 100"/>
    <path class="arc" d="M0 10 A90 90 0 0 1 90 100"/></g></svg>
  <span class="glyph" style="right:6%;top:12%;font-size:15rem;--rot:12deg">?</span>
  <span class="glyph" style="right:38%;top:54%;font-size:7rem;--rot:-14deg;animation-delay:-6s;color:var(--blue)">?</span>
  <span class="glyph" style="left:8%;top:22%;font-size:5rem;--rot:-8deg;animation-delay:-11s;color:var(--warn)">?</span>
</div>
<canvas id="fx" aria-hidden="true"></canvas>
<div class="app">
  <header class="top">
    <button class="brand" id="brand" type="button" aria-label="SuperQuiz home"><span class="q">?</span><span>Super<em>Quiz</em></span></button>
    <button class="live" id="live" type="button" aria-label="Question sources"><i></i><span id="live-text">Checking sources…</span></button>
    <button class="icon-btn" id="open-settings" type="button" aria-label="Settings" title="Settings">⚙</button>
    <a class="icon-btn" id="sc-home" href="/" aria-label="Back to SmoothCast" title="Back to SmoothCast">⌂</a>
  </header>
  <main id="view" class="screen" aria-live="off"></main>
</div>
<div id="layer"></div>
<div id="announce" class="sr" role="status" aria-live="polite"></div>
<noscript><p style="position:relative;z-index:2;padding:24px;color:#F4F7FB">SuperQuiz needs JavaScript.</p></noscript>
<script>"""
