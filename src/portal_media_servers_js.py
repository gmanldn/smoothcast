"""The page's side of the home's own media servers (#493): films under Find, and the host's panel.

Films sit in a section of their own below the shared library's results, so a slow or absent
server never holds up or changes what the room itself finds.
"""

PANEL = r"""
<section id="mediaServersPanel" class="preference-map" hidden aria-labelledby="mediaServersHeading">
<h4 id="mediaServersHeading">Jellyfin, Emby or Plex server in this home</h4>
<p>Optional. Connect a server you already run, and everyone in the room can pick its films, and play them on the room's screens, or on a TV app signed in to a Jellyfin or Emby server. The place where a film stopped goes back to your server. Guests see everything the account you use here can see, and where it stopped watching. The sign-in stays on this computer and is never shown again; your password is not kept. SmoothCast talks to the server unencrypted, so other devices on your network could read the sign-in on its way: use a network you trust, and a password you use nowhere else.</p>
<ul id="mediaServersList" class="find-list" aria-label="Connected media servers"></ul>
<form id="mediaServersForm" class="queue-actions">
<select id="mediaServersKind" aria-label="Kind of server" title="Why use it: Plex is signed in to with a token instead of a name and password."><option value="">Jellyfin or Emby</option><option value="plex">Plex</option></select>
<input id="mediaServersAddress" type="text" maxlength="200" autocomplete="off" autocapitalize="none" spellcheck="false" aria-label="Server address" title="Why use it: the room contacts only this address, on your home network." placeholder="192.168.1.20:8096">
<input id="mediaServersName" type="text" maxlength="200" autocomplete="off" autocapitalize="none" spellcheck="false" aria-label="User name on that server" title="Why use it: the films guests see are the ones this account can see." placeholder="User name">
<input id="mediaServersPassword" type="password" maxlength="500" autocomplete="off" aria-label="Password on that server" title="Why use it: sent once to your server to sign in, and not kept." placeholder="Password">
<button type="submit" id="mediaServersAdd" title="Why use it: sign in and share this server's films with the room.">Sign in</button>
<button type="button" class="secondary" id="mediaServersCode" title="Why use it: sign in to Jellyfin without a password, by typing a short code into an app where you are already signed in.">Use Quick Connect</button></form>
<p id="mediaServersPlexHint" class="field-hint" hidden>Leave the token empty if your Plex server lets this computer in without signing in. Otherwise paste the token of your Plex account: in Plex's web app open a film's menu, choose Get Info, then View XML, and copy what follows X-Plex-Token= in the address. SmoothCast shows only what that account sees, and cannot start films on Plex's own apps.</p>
<p id="mediaServersStatus" role="status" aria-live="polite"></p>
</section>"""

JS = r"""
(()=>{
  const out=$("findResults"),input=$("findInput"),pane=$("findPanel");
  if(!out||!input||!pane)return;
  const make=(tag,name,text)=>{const el=document.createElement(tag);if(name)el.className=name;if(text)el.textContent=text;return el};
  const action=(text,run,why)=>{const b=make("button","tiny",text);b.type="button";b.dataset.entryAction="true";if(why)b.title=why;b.addEventListener("click",()=>run(b));return b};
  const clock=s=>{s=Math.max(0,Math.round(Number(s)||0));const h=Math.floor(s/3600),m=Math.floor(s%3600/60);return(h?h+":"+String(m).padStart(2,"0"):m)+":"+String(s%60).padStart(2,"0")};
  const API="/api/servers/",LISTS=[["latest","Recently added"],["unfinished","Carry on watching"],["everything","All films and shows"]];
  let section=null,live=null,parts=null;
  function build(){                                  // with the first look at Find, not while the page loads
    if(section)return;
    section=make("section");section.id="serverFilms";section.hidden=true;section.setAttribute("aria-label","Films on this home's media servers");
    live=make("div");live.id="serverNow";parts=make("div");parts.id="serverFilmParts";
    section.append(live,parts);out.after(section);
  }
  let generation=0,timer=null,known=null,loaded=false,which="latest",kind="",poll=null,names=new Map();
  const say=(at,text)=>{at.textContent=text};

  // Pictures come one at a time, to stay inside the room's read allowance.
  const pictures=[];let picturing=false;
  function nextPicture(){
    while(pictures.length&&!pictures[0][0].isConnected)pictures.shift();
    if(picturing||!pictures.length)return;
    const [image,source]=pictures.shift();picturing=true;
    const done=()=>{picturing=false;setTimeout(nextPicture,260)};
    image.addEventListener("load",done,{once:true});image.addEventListener("error",()=>{image.hidden=true;done()},{once:true});
    image.src=source;
  }

  function number(film){return Number.isInteger(film.season)&&Number.isInteger(film.episode)?"S"+String(film.season).padStart(2,"0")+"E"+String(film.episode).padStart(2,"0")+" · ":""}
  const name=film=>(film.show&&!film.title.startsWith(film.show)?film.show+" · ":"")+number(film)+film.title;
  function row(server,film){
    const li=make("li","queue-item server-film"),text=make("div"),title=make("strong","",name(film));
    const key=li.dataset.findAnchor="server:"+server.id+":"+film.id;
    const bits=[film.kind==="show"?"Show":"",film.year,film.duration?clock(film.duration):"",film.position>0?"stopped at "+clock(film.position):film.played?"watched":""].filter(Boolean);
    const note=make("p","field-hint");note.setAttribute("role","status");
    notes.set(key,note);if(answers.has(key))note.textContent=answers.get(key);
    if(film.poster){
      const image=make("img","server-poster");image.alt="";image.width=60;image.height=90;text.append(image);
      pictures.push([image,"/api/libraries/servers/poster?server="+encodeURIComponent(server.id)+"&film="+encodeURIComponent(film.id)]);
    }
    text.append(title,make("div","muted",bits.join(" - ")),note);
    const actions=make("div","queue-actions");li.append(text,actions);
    if(film.kind==="show")actions.append(action("Episodes",()=>episodes(server,film)));
    else{
      const add=(text,from)=>{const b=action(text,()=>queue(server,film,from,b),from===0?"Why use it: watch it again from the first minute.":"Why use it: play this on a room screen or on this device"+(film.position>0?", from where "+server.name+" saw it stop.":"."));b.setAttribute("aria-label",text+": "+film.title);return b};
      actions.append(add("Add to Up Next"));
      if(film.position>0)actions.append(add("Add from the start",0));
      if(server.kind==="plex")return li;              // its own apps take orders only through Plex's cloud
      const apps=action("Play on a TV app…",()=>choose(server,film,actions,note),"Why use it: start this on a TV app signed in to "+server.name+".");apps.classList.add("secondary");actions.append(apps);
    }
    actions.lastChild.setAttribute("aria-label",(film.kind==="show"?"Show episodes of ":"Choose where to play ")+film.title);
    return li;
  }

  // New results may take the place of the pressed row while the room answers: the answer goes to the film's new row.
  const notes=new Map(),answers=new Map();
  function answer(server,film,words){
    const key="server:"+server.id+":"+film.id;
    answers.set(key,words);if(notes.has(key))say(notes.get(key),words);setTimeout(()=>{if(answers.get(key)===words)answers.delete(key)},15000);
  }
  async function queue(server,film,from,button){
    const session=csrf;button.disabled=true;answer(server,film,"Adding…");
    try{const d=await post(API+"queue",{server:server.id,film:film.id,...(from===0?{start:0}:{})});if(csrf===session)answer(server,film,d.message==="Added to Up Next."?"Added to Up Next. Open it there to choose a screen or this device.":d.message)}
    catch(err){if(csrf===session)answer(server,film,err.message)}
    finally{button.disabled=false}
  }
  async function choose(server,film,actions,note){
    const session=csrf;say(note,"Looking for apps signed in to "+server.name+"…");
    let found;
    try{found=(await post(API+"players",{server:server.id})).players||[]}
    catch(err){if(csrf===session)say(note,err.message);return}
    if(csrf!==session)return;
    if(!found.length){say(note,"No app is connected to "+server.name+". Open its app on the TV, sign in, then choose Play on a TV app… again.");return}
    say(note,"Choose where to play:");
    const label=p=>p.name+(p.app?" ("+p.app+")":"");
    actions.replaceChildren(...found.map(p=>{
      const b=action(label(p),()=>start(server,film,p,null));
      if(p.busy&&!p.playing)b.title="It is playing something now.";
      return b;
    }));
    if(film.position>0)actions.append(...found.map(p=>{const b=action("From the start: "+p.name,()=>start(server,film,p,0));b.classList.add("secondary");return b}));
    actions.firstChild.focus();
  }
  async function start(server,film,player,from){
    const session=csrf,taken=player.busy&&!player.playing;
    if(taken&&!window.confirm(player.name+" is already playing something. Replace it with "+film.title+"?"))return;
    answer(server,film,"Starting on "+player.name+"…");
    try{
      const d=await post(API+"play",{server:server.id,film:film.id,player:player.id,...(from===null?{}:{value:from}),...(taken?{replace:true}:{})});
      if(csrf!==session)return;
      answer(server,film,d.message||"Sent.");watch();
    }catch(err){if(csrf===session)answer(server,film,err.message)}
  }

  // What the room started, with its controls, for everyone who has Find open.
  function card(server,player){
    const now=player.playing,box=make("div","queue-item server-now"),text=make("div");
    box.dataset.key=server.id+":"+player.id;
    const note=make("p","field-hint");note.setAttribute("role","status");
    if(now.starting)note.textContent="If nothing starts, check that the app is open on the TV.";
    text.append(make("strong","",now.title),make("div","muted",(now.starting?"Starting on ":now.paused?"Paused on ":"Playing on ")+player.name+(now.starting?"":" - "+clock(now.position)+(now.duration?" of "+clock(now.duration):""))),note);
    const actions=make("div","queue-actions");
    const tell=(what,value)=>async()=>{
      try{await post(API+"play",{server:server.id,player:player.id,action:what,...(value===undefined?{}:{value:value()})});setTimeout(refreshNow,700)}
      catch(err){say(note,err.message)}
    };
    if(!now.starting){
      const steps=[[now.paused?"Resume":"Pause",tell(now.paused?"resume":"pause")],
        ["Back 30 s",tell("seek",()=>Math.max(0,now.position-30))],["Forward 30 s",tell("seek",()=>now.duration?Math.min(now.duration-1,now.position+30):now.position+30)],["Stop",tell("stop")]];
      for(const [name,run] of steps){const b=action(name,run);b.setAttribute("aria-label",name+" "+now.title+" on "+player.name);actions.append(b)}
    }
    box.append(text,actions);return box;
  }
  let refreshing=false;
  async function refreshNow(){
    if(refreshing||!csrf||!names.size)return false;
    refreshing=true;const session=csrf,cards=[];
    try{
      for(const server of names.values()){
        try{for(const p of (await post(API+"players",{server:server.id})).players||[])if(p.playing)cards.push(card(server,p))}
        catch(_){}  // a server that is off has nothing to steer
      }
    }finally{refreshing=false}
    if(csrf!==session)return false;
    const held=live.contains(document.activeElement)?[document.activeElement.closest("[data-key]")?.dataset.key,[...document.activeElement.parentNode.children].indexOf(document.activeElement)]:null;
    live.replaceChildren(...cards);
    if(held)cards.find(c=>c.dataset.key===held[0])?.querySelectorAll("button")[held[1]]?.focus();
    return cards.length>0;
  }
  function watch(){
    clearTimeout(poll);
    poll=setTimeout(async()=>{
      if(document.hidden||!pane.getClientRects().length){watch();return}
      if(await refreshNow())watch();
    },3000);
  }

  function part(server,body){
    const box=make("div","server-part"),head=make("div","season-head"),list=make("ul","find-list"),note=make("p","field-hint");
    note.setAttribute("role","status");list.setAttribute("aria-label","Films on "+server.name);
    head.append(make("h3","","On "+server.name+(server.name.toLowerCase().includes(server.kind)?"":" ("+server.kind[0].toUpperCase()+server.kind.slice(1)+")")));
    if(body.show){head.append(make("span","muted",body.showName),action("Back to "+server.name,()=>run()))}
    else if(!body.q){
      const pick=make("select");pick.setAttribute("aria-label","Which films on "+server.name);
      for(const [value,text] of LISTS){const o=make("option","",text);o.value=value;o.selected=value===which;pick.append(o)}
      pick.addEventListener("change",()=>{which=pick.value;run()});head.append(pick);
    }
    box.append(head,list,note);
    const more=action("Load more",async()=>{
      more.disabled=true;const mine=generation;
      try{const d=await post(API+"films",{...body,showName:undefined,server:server.id,offset:Number(more.dataset.offset)});if(mine===generation){fill(d.servers[0]);nextPicture()}}
      catch(err){if(mine===generation){say(note,err.message);more.disabled=false}}
    });more.classList.add("more");more.dataset.offset="0";box.append(more);
    function fill(d){
      list.append(...(d.films||[]).map(film=>row(server,film)));
      more.dataset.offset=String(Number(more.dataset.offset)+12);more.hidden=!d.more;more.disabled=false;
      say(note,d.error||(list.children.length?"":body.q?"Nothing on "+server.name+" matches.":which==="unfinished"&&!body.show?"Nothing was left unfinished.":"No films here yet."));
      if(d.error)note.after(action("Try again",()=>load(body),"Why use it: ask "+server.name+" again once it is on."));
    }
    fill(server);return box;
  }
  async function load(body){
    const mine=++generation,session=csrf;
    if(!session)return;
    build();let d;
    try{d=await post(API+"films",{...body,showName:undefined})}
    catch(err){if(mine===generation&&known)parts.replaceChildren(make("p","field-hint",err.message));return}
    if(mine!==generation||csrf!==session)return;
    known=(d.servers||[]).length>0||(known===true&&body.server);loaded=true;
    if(!body.server)names=new Map((d.servers||[]).map(s=>[s.id,s]));
    pictures.length=0;notes.clear();
    const restore=globalThis.scCaptureFindViewport?.()||(()=>{});
    try{parts.replaceChildren(...(d.servers||[]).map(s=>part(s,body)));shown()}finally{restore()}
    nextPicture();                                   // only once the rows are on the page
  }
  const shown=()=>{build();section.hidden=!known||kind==="music"||/[\w-]+:(?=\S)/.test(input.value)};
  const episodes=(server,film)=>load({server:server.id,show:film.id,showName:film.title});
  function run(){
    clearTimeout(timer);const q=input.value.trim();shown();
    if(known===false&&loaded)return;                 // no server in this home: ask nothing while people type
    if(/[\w-]+:(?=\S)/.test(q))return;                // library filter syntax
    void load(q?{q:q.slice(0,100)}:{list:which});
  }
  input.addEventListener("input",()=>{generation++;clearTimeout(timer);timer=setTimeout(run,350);shown()});
  input.addEventListener("sc-find-submit",run);
  input.addEventListener("sc-find-kind",event=>{kind=event.detail||"";shown()});
  async function open(){if(!csrf)return;loaded=false;run();setTimeout(async()=>{if(await refreshNow())watch()},900)}
  if("IntersectionObserver" in window)new IntersectionObserver(entries=>{if(entries.some(e=>e.isIntersecting)&&!loaded)void open()}).observe(pane);
  window.addEventListener("sc-rejoined",()=>{loaded=false;known=null;if(pane.getClientRects().length)void open()});
  window.addEventListener("sc-media-servers",()=>{loaded=false;known=null});
  window.addEventListener("hashchange",()=>{if(location.hash==="#findPanel"&&!loaded)void open()});
})();
(()=>{
  const box=$("mediaServersPanel"),form=$("mediaServersForm"),list=$("mediaServersList"),status=$("mediaServersStatus");
  if(!box||!form||!list||!status)return;
  const address=$("mediaServersAddress"),name=$("mediaServersName"),password=$("mediaServersPassword"),byCode=$("mediaServersCode"),kind=$("mediaServersKind"),hint=$("mediaServersPlexHint"),add=$("mediaServersAdd");
  const ask=body=>post("/api/settings/servers",body);
  let loaded=false,retryAt=0,waiting=0;
  kind.addEventListener("change",()=>{
    const plex=kind.value==="plex";waiting++;
    name.hidden=byCode.hidden=plex;hint.hidden=!plex;address.placeholder=plex?"192.168.1.20:32400":"192.168.1.20:8096";
    password.placeholder=plex?"Token (may be empty)":"Password";password.setAttribute("aria-label",plex?"Token for that server":"Password on that server");
    password.title=plex?"Why use it: kept on this computer to read your films, and never shown again.":"Why use it: sent once to your server to sign in, and not kept.";
    password.value="";status.textContent="";
  });
  function show(d){
    list.replaceChildren(...(d.servers||[]).map(s=>{
      const li=document.createElement("li"),text=document.createElement("div"),title=document.createElement("strong"),meta=document.createElement("div"),b=document.createElement("button");
      li.className="queue-item";title.textContent=s.name;meta.className="muted";meta.textContent=s.kind[0].toUpperCase()+s.kind.slice(1)+" at "+s.address.replace(/^http:\/\//,"");
      b.type="button";b.className="tiny secondary";b.dataset.server=s.id;b.textContent="Remove";b.setAttribute("aria-label","Remove "+s.name);
      b.addEventListener("click",()=>void change({op:"remove",server:s.id},"Removed. Its films are no longer shown to guests."));
      text.append(title,meta);li.append(text,b);return li;
    }));
    dispatchEvent(new Event("sc-media-servers"));
  }
  async function change(body,done){
    status.textContent="Asking the server…";add.disabled=true;
    try{show(await ask(body));status.textContent=done;return true}
    catch(err){status.textContent=err.message||"That did not work. Try again.";return false}
    finally{add.disabled=false}
  }
  form.addEventListener("submit",async event=>{
    event.preventDefault();waiting++;
    const secret=password.value;password.value="";
    if(await change({op:"add",address:address.value,...(kind.value?{kind:kind.value}:{name:name.value}),password:secret},"Connected. Its films now appear under Find.")){address.value="";name.value=""}
  });
  byCode.addEventListener("click",async()=>{
    const mine=++waiting;status.textContent="Asking for a code…";
    try{
      const d=await ask({op:"code",address:address.value});
      status.textContent="In an app signed in to that server, open your profile, choose Quick Connect and type "+d.code+". Waiting…";
      for(let tries=0;tries<200;tries++){
        await new Promise(resolve=>setTimeout(resolve,3000));
        if(mine!==waiting)return;
        const state=await ask({op:"check",ticket:d.ticket});
        if(state.connected){show(state);address.value="";status.textContent="Connected. Its films now appear under Find.";return}
      }
      status.textContent="That code has expired. Ask for a new one.";
    }catch(err){if(mine===waiting)status.textContent=err.message||"That did not work. Try again."}
  });
  setInterval(()=>{
    const host=typeof lastRoom!=="undefined"&&lastRoom?.can_rename===true;
    if(box.hidden===host)box.hidden=!host;
    if(!host){loaded=false;return}
    if(loaded||Date.now()<retryAt||!box.getClientRects().length)return;
    loaded=true;
    ask({op:"list"}).then(show).catch(()=>{loaded=false;retryAt=Date.now()+15000});
  },1500);
})();
"""

CSS = r"""
#serverFilms .server-poster{float:left;width:60px;height:90px;object-fit:cover;border-radius:var(--sc-radius-sm);margin:0 var(--sc-space-sm) var(--sc-space-sm) 0}
#findPanel #serverFilms .server-now{margin:var(--sc-space-sm) 0}
@media(min-width:820px){#findPanel #serverFilms .server-film{flex-direction:row;align-items:center}#findPanel #serverFilms .server-film>.queue-actions{width:auto;flex:0 0 auto;max-width:50%}}
"""
