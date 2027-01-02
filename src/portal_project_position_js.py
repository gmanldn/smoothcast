"""Page script: playhead position projection (#8237).

Extracted from ``portal_page_js``. ``projectPosition`` extrapolates the last pushed position
by snapshot age and elapsed time at the reported rate (clamped 0.05..4, lead capped at six
hours, never past a confirmed duration). Pure, DOM-free, GTK-free and dependency-free.
"""

from __future__ import annotations

SCRIPT = r"""function projectPosition(s,ageMs,sinceMs){const p=Number(s.position),d=Number(s.duration),dur=s.duration_catalogue_estimate!==true&&s.external_provenance!=="provider"&&s.external_provenance!=="estimate"&&Number.isFinite(d)&&d>0?d:0;if(!Number.isFinite(p)||p<0)return 0;if(s.state!=="PLAYING")return dur?Math.min(p,dur):p;const rate=s.rate,speed=typeof rate==="number"&&Number.isFinite(rate)&&rate>=0.05&&rate<=4?rate:1;const lead=Math.min(Math.max(0,Number(ageMs)||0)+Math.max(0,Number(sinceMs)||0),21600000)/1000,v=p+lead*speed;return dur?Math.min(v,dur):v}
"""
