"""The transcript view's part for correcting a line: the host edits, everyone's page follows."""
from __future__ import annotations

import transcript_words

FIX_JS = r"""function offerFix(row){
  row.fix=el("button","Edit","fix secondary");row.fix.type="button";row.fix.setAttribute("aria-label","Correct the line at "+clock(row.cue.start));
  row.fix.addEventListener("click",()=>edit(row));row.node.append(row.fix);
}
function edit(row){
  const box=el("div","","edit"),field=el("textarea"),keep=el("button","Save"),leave=el("button","Cancel","secondary");
  field.dir="auto";field.value=row.cue.text;field.maxLength=__LINE_CHARS__;field.setAttribute("aria-label","Words of the line at "+clock(row.cue.start));
  keep.type=leave.type="button";box.append(field,keep,leave);row.words.replaceWith(box);row.fix.hidden=true;
  const close=()=>{box.replaceWith(row.words);row.fix.hidden=false;row.fix.focus()};
  leave.addEventListener("click",close);
  keep.addEventListener("click",async()=>{const text=field.value;close();if(text!==row.cue.text)await correct(row.cue,text)});
  field.addEventListener("keydown",event=>{
    if(event.key==="Escape"){event.preventDefault();event.stopPropagation();close()}
    else if(event.key==="Enter"&&!event.shiftKey&&!event.isComposing){event.preventDefault();keep.click()}
  });
  field.focus();
}
async function correct(cue,text){
  const before=cue.text,of=token;
  await control("correct",{token:of,line:cue.line,text});
  if(!refusal){undo={cue,text:before,of};draw()}
}
// Corrections made by anyone, in the order they were made. Without words a line is taken out.
function amend(list){
  let moved=false;
  for(const [line,text] of list){
    const row=rows.find(r=>r.cue.line===line),cue=row?row.cue:gone.find(c=>c.line===line);
    if(!cue)continue;
    if(row&&text){cue.text=text;mark(row)}else{cue.text=text;moved=true}
  }
  if(moved)redraw([]);
}""".replace("__LINE_CHARS__", str(transcript_words.LINE_CHARS))
