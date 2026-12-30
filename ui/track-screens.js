// UI block: the media screens of the current track's card (#266). The owner 2026-12-29: more to look at in the track
// block, so the eye stays on it; its four corners are four screens for different media about the track. The window is
// an indicator: nothing here can be clicked, the screens change by themselves with the song.
//
//   top left   the music video          top right    a live performance
//   bottom left the lyrics               bottom right Genius notes on what the lines mean
//
// One screen is large at a time, the others stay small in their corners; screens without content are left out. The
// lyrics show the lines around the current one with the word being sung lit and the Russian line under it; a small
// lyrics screen shows the current word alone, large. Videos are muted (the sound stays the player's) and come from
// YouTube's own embedded player. Under reduced motion the focus stays put and videos show still pictures.
// The worker finds the media (/api/track-media, track_media/ in the worker); without it the card keeps its cover.
// See ui/README.md for what a block is. host.cur() is the track on show, host.position() its position in seconds,
// host.playing() whether it is heard, host.next() the next track, host.api(path) asks the worker.
export function mount(host, saved){
  const {$}=host;
  const CORNERS=['clip','live','lyrics','genius'];                 // top left, top right, bottom left, bottom right
  const PLACE={clip:[0,0],live:[1,0],lyrics:[0,1],genius:[1,1]};   // [column, row]
  const LABEL={clip:'Clip',live:'Live',lyrics:'Lyrics',genius:'Genius'};
  const SLOT=12;                    // seconds a screen keeps the focus
  const BIG_W=.68, BIG_H=.72;       // the share of the stage the large screen takes
  const GAP=6;
  const ASK_EVERY=3000, MISSING_WAIT=60000;   // ms between asks while the worker is still looking; after a 404
  const VIDEO_ID=/^[A-Za-z0-9_-]{11}$/;
  const EMBED='https://www.youtube-nocookie.com';

  // What the worker said, per track key (a few, handed to a new version of this file).
  const media=new Map(Object.entries(saved?.media&&typeof saved.media==='object'?saved.media:{}));
  const asked=new Map();            // key -> time of the last ask
  let missingUntil=0;               // the worker has no /api/track-media: ask again after this time
  let shown=null;                   // {key, screens:{name:{node,...}}, focus, size, rects}

  const now=()=>host.now();
  const keyOf=track=>String(track?.videoId??track?.queue_id??'');

  // ---- what the worker found, in the shape the screens need ----
  function videoOf(part){ return part&&typeof part.id==='string'&&VIDEO_ID.test(part.id)?part:null }
  function linesOf(data){
    const lines=Array.isArray(data?.lyrics?.lines)?data.lyrics.lines:[];
    return lines.filter(l=>l&&typeof l.text==='string'&&l.text.trim());
  }
  function timedOf(data){ return !!data?.lyrics?.timed&&linesOf(data).every(l=>Number.isFinite(l.start)&&Number.isFinite(l.end)) }
  function notesOf(data){
    const notes=Array.isArray(data?.genius?.notes)?data.genius.notes:[];
    return notes.filter(n=>n&&typeof n.text==='string'&&n.text.trim());
  }
  function present(data){
    if(!data) return [];
    const about=typeof data.genius?.about==='string'&&data.genius.about.trim();
    return CORNERS.filter(name=>name==='clip'?videoOf(data.clip):name==='live'?videoOf(data.live):
      name==='lyrics'?linesOf(data).length>0:notesOf(data).length>0||!!about);
  }

  // ---- which screen is large: a rule of the song's position alone, so the same moment always looks the same ----
  // The song is cut into slots of SLOT seconds. A slot with singing goes lyrics, clip, lyrics, live, lyrics, Genius;
  // a slot without singing (the intro, a solo, the end) goes clip, live, Genius. Genius takes a slot only when a note
  // belongs to a line sung in it, or when it has only the song's description and nothing is sung. A screen that is
  // not there gives its turn to the next one in the order.
  function focusAt(t,data,screens=present(data)){
    if(!screens.length) return null;
    if(screens.length===1) return screens[0];
    const slot=Math.floor(Math.max(0,t)/SLOT), from=slot*SLOT, to=from+SLOT;
    const lines=linesOf(data), timed=timedOf(data);
    const sung=timed&&lines.some(l=>l.start<to&&l.end>from);
    const noted=notesOf(data).some(n=>Number.isInteger(n.line)&&lines[n.line]&&timed&&lines[n.line].start>=from&&lines[n.line].start<to);
    const order=sung?['lyrics','clip','lyrics','live','lyrics','genius']:timed?['clip','live','genius']:['clip','lyrics','live','genius'];
    const usable=name=>screens.includes(name)&&(name!=='genius'||noted||(!sung&&!notesOf(data).length));
    for(let step=0;step<order.length;step++){
      const name=order[(slot+step)%order.length];
      if(usable(name)) return name;
    }
    return screens.find(name=>name!=='genius'||usable(name))??screens[0];
  }

  // ---- where each screen goes: the four corners of the stage around a cross that moves away from the large one ----
  function layout(screens,focus,width,height){
    if(!screens.length||!focus) return {};
    if(screens.length===1||width<460||height<190) return {[focus]:{x:0,y:0,w:width,h:height}};
    const [fc,fr]=PLACE[focus];
    const left=(fc===0?BIG_W:1-BIG_W)*width, top=(fr===0?BIG_H:1-BIG_H)*height;
    const rows=[0,1].map(r=>screens.filter(name=>PLACE[name][1]===r)).filter(row=>row.length);
    const rects={};
    rows.forEach((row,i)=>{
      const r=PLACE[row[0]][1];
      const y=rows.length===1?0:r===0?0:top+GAP/2, h=rows.length===1?height:r===0?top-GAP/2:height-top-GAP/2;
      for(const name of row){
        const c=PLACE[name][0];
        rects[name]=row.length===1?{x:0,y,w:width,h}:{x:c===0?0:left+GAP/2,y,w:c===0?left-GAP/2:width-left-GAP/2,h};
      }
    });
    for(const rect of Object.values(rects)) for(const k of ['x','y','w','h']) rect[k]=Math.round(rect[k]);
    return rects;
  }

  // ---- lyrics: the line being sung and the word in it ----
  function lineAt(t,lines){
    let index=-1;
    for(let i=0;i<lines.length;i++){ if(lines[i].start<=t) index=i; else break }
    return index;
  }
  function wordAt(t,line){
    const words=Array.isArray(line?.words)?line.words:[];
    let index=-1;
    for(let i=0;i<words.length;i++){ if(Number.isFinite(words[i].start)&&words[i].start<=t) index=i; else break }
    return index;
  }

  // ---- the embedded video: YouTube's own player, muted, without controls, starting near the song's position ----
  function embedUrl(id,start){
    if(!VIDEO_ID.test(String(id))) return null;
    const params=new URLSearchParams({autoplay:'1',mute:'1',controls:'0',disablekb:'1',fs:'0',iv_load_policy:'3',loop:'1',
      playlist:id,playsinline:'1',rel:'0',enablejsapi:'1',start:String(Math.max(0,Math.floor(start||0)))});
    try{ params.set('origin',location.origin) }catch{}
    return EMBED+'/embed/'+id+'?'+params;
  }
  function posterUrl(id){ return VIDEO_ID.test(String(id))?'https://i.ytimg.com/vi/'+id+'/hqdefault.jpg':null }
  function command(frame,func){
    try{ frame.contentWindow?.postMessage(JSON.stringify({event:'command',func,args:[]}),EMBED) }catch{}
  }

  // ---- building the screens ----
  const make=(tag,name)=>{ const node=document.createElement(tag); if(name) node.className=name; return node };
  function buildScreen(name){
    const node=make('div','track-screen');
    node.dataset.screen=name;
    const label=make('span','screen-label'); label.textContent=LABEL[name];
    const body=make('div','screen-body');
    node.appendChild(body); node.appendChild(label);
    return {node,body,label};
  }
  function fillVideo(screen,part){
    screen.video=part; screen.body.textContent='';
    const poster=make('img','screen-poster');
    poster.setAttribute('alt',''); poster.setAttribute('decoding','async'); poster.setAttribute('referrerpolicy','no-referrer');
    poster.onerror=()=>{ poster.hidden=true };
    poster.setAttribute('src',posterUrl(part.id));
    screen.body.appendChild(poster);
    const caption=make('div','screen-caption'); caption.textContent=part.title||'';
    screen.body.appendChild(caption);
    screen.frame=null;
  }
  // The player is made once the screen is big enough to see it, the window is shown, and motion is welcome.
  function placeFrame(screen,rect,focused){
    const wanted=!host.reducedMotion()&&document.visibilityState!=='hidden'&&rect.w>=120&&rect.h>=68;
    if(wanted&&!screen.frame){
      const url=embedUrl(screen.video.id,screen.name==='clip'?host.position():0);
      if(url){
        const frame=make('iframe','screen-frame');
        frame.setAttribute('src',url);
        frame.setAttribute('title',LABEL[screen.name]+': '+(screen.video.title||'video'));
        frame.setAttribute('allow','autoplay; encrypted-media; picture-in-picture');
        frame.setAttribute('referrerpolicy','strict-origin-when-cross-origin');
        frame.setAttribute('tabindex','-1');
        frame.setAttribute('loading','eager');
        frame.onload=()=>{ screen.sent=null };   // tell the new player whether to play on the next tick
        screen.frame=frame; screen.sent=null;
        screen.body.insertBefore(frame,screen.body.children[1]||null);
      }
    }
    if(!screen.frame) return;
    // Large: the whole picture, centred. Small: the picture fills its corner and is cut at the edges.
    const ratio=16/9, fill=focused?Math.min(rect.w/ratio,rect.h):Math.max(rect.w/ratio,rect.h);
    const h=Math.round(fill), w=Math.round(fill*ratio);
    Object.assign(screen.frame.style,{width:w+'px',height:h+'px',left:Math.round((rect.w-w)/2)+'px',top:Math.round((rect.h-h)/2)+'px'});
  }
  function fillLyrics(screen,data){
    screen.lines=linesOf(data); screen.timed=timedOf(data);
    screen.credit=data.lyrics?.credit||data.lyrics?.source||'';
    screen.drawn=null;
  }
  function drawLyrics(screen,t,focused){
    const lines=screen.lines, i=screen.timed?lineAt(t,lines):-1;
    const line=lines[i], gap=screen.timed&&(!line||t>line.end+1.5);
    const j=line&&!gap?wordAt(t,line):-1;
    const signature=[focused,i,j,gap,screen.rect?.h].join(' ');
    if(screen.drawn===signature) return;
    screen.drawn=signature;
    const body=screen.body; body.textContent='';
    if(!focused){
      // Small: one word at a time, large, in one place (RSVP), the Russian line under it.
      const box=make('div','lyrics-word');
      const word=make('div','rsvp');
      const words=Array.isArray(line?.words)?line.words:[];
      word.textContent=!screen.timed?(lines[0]?.text||''):gap?(lines[i+1]?.text.split(/\s+/)[0]||'♪'):(words[j]?.text??words[0]?.text??line?.text??'♪');
      if(gap) word.dataset.upcoming='';
      box.appendChild(word);
      const ru=make('div','lyric-ru'); ru.textContent=gap?'':(line?.ru||'');
      if(ru.textContent) box.appendChild(ru);
      body.appendChild(box);
      return;
    }
    const box=make('div','lyrics');
    if(!screen.timed){
      // No timings: the whole text, as much as fits, each line with its Russian under it.
      box.dataset.untimed='';
      for(const each of lines){
        const row=make('div','lyric-line'); row.textContent=each.text; box.appendChild(row);
        if(each.ru){ const ru=make('div','lyric-ru'); ru.textContent=each.ru; box.appendChild(ru) }
      }
    }else{
      const from=Math.max(0,(i<0?0:i)-2), to=Math.min(lines.length,(i<0?0:i)+4);
      for(let k=from;k<to;k++){
        const each=lines[k], row=make('div','lyric-line');
        if(k===i&&!gap){
          row.dataset.now='';
          const words=Array.isArray(each.words)&&each.words.length?each.words:[{text:each.text}];
          words.forEach((word,n)=>{
            const span=make('span','lyric-word'); span.textContent=word.text;
            if(n<j) span.dataset.sung=''; else if(n===j) span.dataset.now='';
            row.appendChild(span);
            if(n<words.length-1) row.appendChild(document.createTextNode?document.createTextNode(' '):make('span'));
          });
        }else{
          row.textContent=each.text;
          if(k<i) row.dataset.past='';
        }
        box.appendChild(row);
        if(k===i&&!gap&&each.ru){ const ru=make('div','lyric-ru'); ru.dataset.now=''; ru.textContent=each.ru; box.appendChild(ru) }
      }
    }
    body.appendChild(box);
    if(screen.credit){ const credit=make('div','screen-credit'); credit.textContent=screen.credit; body.appendChild(credit) }
  }
  function fillGenius(screen,data){
    screen.notes=notesOf(data); screen.lines=linesOf(data); screen.timed=timedOf(data);
    screen.about=String(data.genius?.about_ru||data.genius?.about||'').trim();
    screen.drawn=null;
  }
  // The note on the line just sung (or the last one before it); before any note, the song's description.
  function noteAt(t,screen){
    const i=screen.timed?lineAt(t,screen.lines):-1;
    let best=null;
    for(const note of screen.notes){
      if(!Number.isInteger(note.line)||note.line>i) continue;
      if(!best||note.line>=best.line) best=note;
    }
    if(!best&&!screen.about) best=screen.notes[0]??null;
    return best;
  }
  function drawGenius(screen,t,focused){
    const note=noteAt(t,screen);
    const signature=[focused,note?screen.notes.indexOf(note):-1,screen.rect?.h].join(' ');
    if(screen.drawn===signature) return;
    screen.drawn=signature;
    const body=screen.body; body.textContent='';
    const box=make('div','genius');
    if(note){
      const quote=make('div','genius-fragment'); quote.textContent='«'+String(note.fragment||'').trim()+'»';
      if(note.fragment) box.appendChild(quote);
      if(focused){ const text=make('div','genius-note'); text.textContent=note.ru||note.text; box.appendChild(text) }
    }else{
      const text=make('div','genius-note'); text.textContent=screen.about; box.appendChild(text);
    }
    body.appendChild(box);
    if(focused){ const credit=make('div','screen-credit'); credit.textContent='Genius'; body.appendChild(credit) }
  }

  // ---- the stage ----
  function stageSize(){
    const box=$('track-screens').getBoundingClientRect?.();
    return box?{w:Math.round(box.width),h:Math.round(box.height)}:{w:0,h:0};
  }
  function clear(){
    const stage=$('track-screens');
    for(const screen of Object.values(shown?.screens||{})) screen.node.remove();
    stage.textContent='';
    delete $('track-current').dataset.screens;
    shown=null;
  }
  function build(key,data){
    clear();
    const screens={};
    for(const name of present(data)){
      const screen=buildScreen(name); screen.name=name;
      if(name==='clip'||name==='live') fillVideo(screen,videoOf(data[name]));
      else if(name==='lyrics') fillLyrics(screen,data);
      else fillGenius(screen,data);
      screens[name]=screen;
    }
    shown={key,data,screens,focus:null,size:null};
  }
  // Put every screen in its place. A new focus moves the screens to their new places over 0.6 s.
  function place(t,force){
    const names=Object.keys(shown.screens), row=$('track-current');
    const focus=host.reducedMotion()?(names.includes('lyrics')?'lyrics':names[0]):focusAt(t,shown.data,names);
    row.dataset.screens='';   // the stage takes the cover's room; measured, and given back when it is too small
    const size=stageSize();
    if(size.w<200||size.h<110||!names.length){
      delete row.dataset.screens;
      for(const screen of Object.values(shown.screens)){ screen.node.remove(); screen.rect=null }
      shown.focus=null; shown.size=null; return;
    }
    if(!force&&focus===shown.focus&&shown.size?.w===size.w&&shown.size?.h===size.h) return;
    const animate=shown.focus&&focus!==shown.focus&&!force&&!host.reducedMotion();
    const rects=layout(names,focus,size.w,size.h), stage=$('track-screens');
    for(const name of names){
      const screen=shown.screens[name], rect=rects[name], before=screen.rect;
      if(!rect){ screen.node.remove(); screen.rect=null; continue }
      if(screen.node.parentNode!==stage) stage.appendChild(screen.node);
      const focused=name===focus;
      screen.node.dataset.focus=String(focused);
      Object.assign(screen.node.style,{left:rect.x+'px',top:rect.y+'px',width:rect.w+'px',height:rect.h+'px'});
      if(animate&&before) screen.node.animate?.([
        {left:before.x+'px',top:before.y+'px',width:before.w+'px',height:before.h+'px'},
        {left:rect.x+'px',top:rect.y+'px',width:rect.w+'px',height:rect.h+'px'}],{duration:600,easing:'ease-in-out'});
      screen.rect=rect; screen.drawn=null;
      if(screen.video) placeFrame(screen,rect,focused);
    }
    shown.focus=focus; shown.size=size;
  }
  function draw(){
    if(!shown) return;
    const t=host.position();
    place(t,false);
    if(!shown.focus) return;
    for(const [name,screen] of Object.entries(shown.screens)){
      if(!screen.rect) continue;
      const focused=name===shown.focus;
      if(name==='lyrics') drawLyrics(screen,t,focused);
      else if(name==='genius') drawGenius(screen,t,focused);
      else if(screen.frame){
        // The video plays while the song is heard and the window is shown, and waits while it is not.
        const play=host.playing()&&document.visibilityState!=='hidden';
        if(screen.sent!==play){ command(screen.frame,play?'playVideo':'pauseVideo'); command(screen.frame,'mute'); screen.sent=play }
      }
    }
  }
  function render(){
    const track=host.cur();
    if(!track){ if(shown) clear(); return }
    const key=keyOf(track), data=media.get(key);
    if(!shown||shown.key!==key||shown.data!==data){
      if(!data||!present(data).length){ if(shown) clear(); shown=null; return }
      build(key,data);
    }
    place(host.position(),true);
    draw();
  }

  // ---- asking the worker ----
  async function ask(track){
    const key=keyOf(track);
    if(!key) return;
    asked.set(key,now());
    const params=new URLSearchParams({v:String(track.videoId??key),artist:String(track.artists||''),title:String(track.title||'')});
    if(Number.isFinite(track.duration_s)) params.set('duration',String(track.duration_s));
    try{
      const data=await host.api('/api/track-media?'+params);
      if(!data||typeof data!=='object') return;
      media.set(key,data);
      while(media.size>6) media.delete(media.keys().next().value);
      if(keyOf(host.cur())===key) render();
    }catch(error){
      if(String(error?.message||error).includes('404')) missingUntil=now()+MISSING_WAIT;
    }
  }
  function due(track){
    const key=keyOf(track);
    if(!key) return false;
    const data=media.get(key), last=asked.get(key)??-Infinity;
    if(data&&!(Array.isArray(data.pending)&&data.pending.length)) return false;
    return now()-last>=ASK_EVERY;
  }
  // The page calls this every few seconds: the current track first, then the next one, so its media are ready.
  async function refresh(){
    if(now()<missingUntil) return;
    const track=host.cur(), next=host.next();
    if(track&&due(track)) await ask(track);
    else if(next&&!media.has(keyOf(next))&&due(next)) await ask(next);
  }
  function dispose(){ clear() }
  return {render, refresh, tick:draw, dispose, remounted(){ render() },
    state:()=>({media:Object.fromEntries(media)}),
    focusAt, layout, lineAt, wordAt, embedUrl, present, noteAt:(t,data)=>noteAt(t,{notes:notesOf(data),lines:linesOf(data),
      timed:timedOf(data),about:String(data?.genius?.about_ru||data?.genius?.about||'').trim()}),
    shownFocus:()=>shown?.focus??null};
}
