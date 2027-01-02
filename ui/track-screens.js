// UI block: the media screens of the current track's card (#266). The owner 2026-12-29: more to look at in the track
// block, so the eye stays on it; its four corners are four screens for different media about the track. The window is
// an indicator: nothing here can be clicked, the screens change by themselves with the song.
//
//   top left   the music video          top right    a live performance
//   bottom left the lyrics               bottom right Genius notes on what the lines mean
//
// One screen is large at a time, the others stay small in their corners; screens without content are left out. The
// large lyrics show the current line with the word being sung lit and the Russian line under it, and beside it the
// whole text, a page at a time; the small ones show the current word alone. A Genius note that does not fit ends with
// an ellipsis, small or large. Videos are muted (the sound stays the
// player's) and play in YouTube's own embedded player, inside /video (app/video.html): record labels' videos refuse a
// page whose address is a bare IP, as the player's is, and that page is served from localhost. A video is shown once it
// really plays; until then, and when it cannot, its still picture stays. Neither ever shows black bars (the owner
// 2026-12-31): the bars of each video are measured on its still frames and left outside the screen. Under reduced motion the focus stays put and
// videos show still pictures. The clip starts near the song's position and is not moved again after a seek.
// The worker finds the media (/api/track-media, track_media/ in the worker); without it the card keeps its cover.
// See ui/README.md for what a block is. host.cur() is the track on show, host.position() its position in seconds,
// host.playing() whether it is heard, host.next() the next track, host.api(path) asks the worker; the page hands the
// messages of /video frames to heard(event). host.quiet: a guest or preview page, which asks the worker nothing.
// host.record(data), where there is one, sends the worker one line per video: how long it took to be shown (#497).
export function mount(host, saved){
  const {$}=host;
  const CORNERS=['clip','live','lyrics','genius'];                 // top left, top right, bottom left, bottom right
  const PLACE={clip:[0,0],live:[1,0],lyrics:[0,1],genius:[1,1]};   // [column, row]
  const LABEL={clip:'Clip',live:'Live',lyrics:'Lyrics',genius:'Genius'};
  const SLOT=12;                    // seconds a screen keeps the focus
  // The share of the stage the large screen takes: a video needs height, text needs width.
  const BIG={clip:[.56,.76],live:[.56,.76],lyrics:[.66,.56],genius:[.6,.56]};
  const GAP=6, COLUMN_MIN=90;
  const GLIDE={duration:600,easing:'ease-in-out'};
  const ASK_EVERY=3000, MISSING_WAIT=60000;   // ms between asks while the worker is still looking; after a 404
  const ANSWER_WAIT=60000;                    // ms after which an unanswered question no longer holds up the next
  const VIDEO_ID=/^[A-Za-z0-9_-]{11}$/;
  // YouTube's stills are 4:3 with the whole video fitted inside, as its player fits a video into a 4:3 frame. So one
  // pair of numbers says where the bars are in both: the share of the width on each side, and of the height above and
  // below. Until a video is measured it counts as 16:9 without bars of its own.
  const FRAME=4/3, WIDE={x:0,y:.125};
  const BAR_MAX=.35;                // a wider dark edge is a dark scene, not a bar (upright footage in a 16:9 file has .34)
  const BAR_EDGE=.006;              // the soft edge of a bar goes as well
  const DARK=24;                    // the brightest channel (0-255) of a bar's pixel
  const NO_STILL=120;               // the width of the grey picture YouTube answers with when a still does not exist
  const MEASURE_WAIT=5000;          // ms a video that plays waits for its measurement before it is shown anyway
  // Nothing is drawn larger than its source (the owner 2026-12-31): a screen takes the sharpest still there is, and one
  // whose picture is still too small becomes smaller. oar1 is a frame in the video's own size.
  const STILLS=['maxresdefault','oar1','sddefault','hqdefault'];
  const SMALLEST={w:160,h:90};      // a picture that cannot fill even this has no screen
  // What YouTube calls the quality of the stream it sends: the lines of a 16:9 picture.
  const LINES={tiny:144,small:240,medium:360,large:480,hd720:720,hd1080:1080,hd1440:1440,hd2160:2160,highres:4320};
  const PLAYER_WIDTH=1280;          // YouTube picks the quality by the player's size: it is laid out this large at least
  const SILENT_WAIT=20000;          // ms a video that was told to play may say nothing
  const SHARP_WAIT=8000;            // ms a video that plays has to become sharp enough for its screen
  const ENOUGH=360;                 // the fewest lines worth showing in place of a sharp still, and those of a quality never named

  // What the worker said, per track key (a few, handed to a new version of this file).
  const media=new Map(Object.entries(saved?.media&&typeof saved.media==='object'?saved.media:{}));
  const asked=new Map();            // key -> time of the last ask
  const ready=new Map();            // video id -> its stills, loaded and read (prepare, #504)
  let asking=-Infinity;             // when the question to the worker that is not answered yet was asked
  let missingUntil=0;               // the worker has no /api/track-media: ask again after this time
  let shown=null;                   // {key, data, screens:{name:{node,...}}, focus, size, changed}
  let disposed=false;               // a newer version of this file took over: a late answer is not drawn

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
  // The song is cut into slots of SLOT seconds. While something is sung, every second slot is the lyrics; the slots
  // between them go to a Genius note, when a line sung now or a slot ago has one, and to the videos in turn, never to
  // Genius twice in a row. Without singing (the intro, a solo, the end) the videos take turns, and the song's
  // description after them when Genius has no notes. Lyrics without times: every screen in turn.
  function focusAt(t,data,screens=present(data)){
    if(screens.length<2) return screens[0]??null;
    const slot=Math.floor(Math.max(0,t)/SLOT), has=name=>screens.includes(name);
    if(!timedOf(data)||!has('lyrics')){
      const order=['clip','lyrics','live','genius'].filter(has);
      return order[slot%order.length];
    }
    const lines=linesOf(data), notes=notesOf(data).filter(note=>lines[note.line]), videos=['clip','live'].filter(has), sung=new Set(), noted=new Set();
    for(const line of lines) for(let s=Math.floor(line.start/SLOT);s<=slot&&s*SLOT<line.end;s++) sung.add(s);
    for(const note of notes){
      const s=Math.floor(lines[note.line].start/SLOT); noted.add(s).add(s+1);
    }
    let focus=null, side=null, turns=0;   // side: the last screen between the lyrics' own slots; turns: videos so far
    for(let s=0;s<=slot;s++){
      if(sung.has(s)&&focus!=='lyrics'){ focus='lyrics'; continue }
      const genius=has('genius')&&side!=='genius'&&(notes.length?noted.has(s):!sung.has(s)&&turns>0&&turns%2===0);
      if(genius) focus=side='genius';
      else if(videos.length) focus=side=videos[turns++%videos.length];
      else focus=side=sung.has(s)||!has('genius')?'lyrics':'genius';
    }
    return focus;
  }

  // ---- where each screen goes: always its own corner; the row with the large screen is taller, and that screen wider ----
  // `limits` holds the largest size of a screen whose picture would be stretched beyond it: {name:{w,h}}. Such a screen
  // stays in its corner, and the others take the room it leaves.
  function layout(screens,focus,width,height,limits={}){
    if(!screens.length||!focus) return {};
    const free={w:Infinity,h:Infinity}, limit=name=>limits[name]??free;
    const alone=name=>{
      const w=Math.min(width,limit(name).w), h=Math.min(height,limit(name).h);
      return {[name]:{x:PLACE[name][0]?width-w:0,y:PLACE[name][1]?height-h:0,w,h}};
    };
    // A tall stage (the docked playlist's room under the cards, #382) stacks the screens in one column, in the order
    // of their corners: the large one takes half the height (a video no more than its 16:9 picture), the others share
    // the rest, and those that would be lower than COLUMN_MIN go, from the bottom.
    if(screens.length>1&&height>=1.3*width&&width>=200){
      let shown=[...screens].sort((a,b)=>PLACE[a][1]-PLACE[b][1]||PLACE[a][0]-PLACE[b][0]);
      // A large video is no taller than its 16:9 picture, so it is not cut to a narrow slice.
      const big=()=>Math.round(Math.min((height-GAP*(shown.length-1))*.5,(focus==='clip'||focus==='live')?width*9/16:Infinity));
      while(shown.length>1&&(height-big()-GAP*(shown.length-1))/(shown.length-1)<COLUMN_MIN){
        const drop=shown.findLastIndex(name=>name!==focus); shown.splice(drop,1);
      }
      if(shown.length===1) return alone(focus);
      const large=big(), small=Math.floor((height-large-GAP*(shown.length-1))/(shown.length-1)), rects={};
      const high=name=>name===focus?large:small, texts=shown.filter(name=>name==='lyrics'||name==='genius');
      const spare=shown.reduce((sum,name)=>sum+Math.max(0,high(name)-limit(name).h),0);
      let y=0;
      for(const name of shown){
        const w=Math.min(width,limit(name).w), h=Math.min(high(name)+(texts.includes(name)?Math.floor(spare/texts.length):0),limit(name).h);
        rects[name]={x:PLACE[name][0]?width-w:0,y,w,h}; y+=h+GAP;
      }
      return rects;
    }
    if(screens.length===1||width<460||height<190) return alone(focus);
    const [bigW,bigH]=BIG[focus], fr=PLACE[focus][1];
    const rows=[0,1].map(r=>screens.filter(name=>PLACE[name][1]===r)).filter(row=>row.length);
    const rects={};
    let y=0;
    for(const row of rows){
      // A lower row takes the height that the pictures above it cannot fill, and a screen the width its neighbour cannot.
      const last=row===rows.at(-1), tall=Math.max(...row.map(name=>limit(name).h));
      const h=last?height-y:Math.min((height-GAP)*(PLACE[row[0]][1]===fr?bigH:1-bigH),tall);
      const wide=row.map(name=>Math.min(limit(name).w,row.length===1?width:(width-GAP)*(name===focus?bigW:row.includes(focus)?1-bigW:.5)));
      let spare=width-GAP*(row.length-1)-wide.reduce((sum,w)=>sum+w,0);
      row.forEach((name,i)=>{ const more=Math.min(spare,limit(name).w-wide[i]); wide[i]+=more; spare-=more });
      row.forEach((name,i)=>{ rects[name]={x:PLACE[name][0]?width-wide[i]:0,y,w:wide[i],h:Math.min(h,limit(name).h)} });
      y+=h+GAP;
    }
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

  // ---- the embedded video: /video on localhost holds YouTube's player, muted, near the song's position ----
  const videoOrigin=()=>'http://localhost'+(location.port?':'+location.port:'');
  function embedUrl(id,start){
    if(!VIDEO_ID.test(String(id))) return null;
    return videoOrigin()+'/video?v='+id+'&start='+Math.max(0,Math.floor(start||0));
  }
  // The bars of a still: rows and columns at the edges where at most 1% of the pixels are not black. A bar is the same
  // on both sides, so the thinner side counts; a dark ground or a dark wall on one side is no bar. null: all black.
  function barsOf(pixels,width,height){
    const lit=(x,y)=>{ const at=(y*width+x)*4; return Math.max(pixels[at],pixels[at+1],pixels[at+2])>DARK };
    const black=(length,each)=>{ let n=0; for(let i=0;i<length;i++) if(each(i)&&++n>length*.01) return false; return true };
    let top=0, bottom=0, left=0, right=0;
    while(top<height&&black(width,x=>lit(x,top))) top++;
    if(top===height) return null;
    while(black(width,x=>lit(x,height-1-bottom))) bottom++;
    const rows=height-top-bottom;
    while(left<width&&black(rows,y=>lit(left,top+y))) left++;
    if(left===width) return null;
    while(black(rows,y=>lit(width-1-right,top+y))) right++;
    return {x:Math.min(left,right)/width,y:Math.min(top,bottom)/height};
  }
  // What stills of one video say together: a bar is there in all of them, a dark scene only in some. `shape` is the
  // video's own width / height, when known: the stills of an upright video have a blurred picture at the sides, where its
  // player shows black.
  function commonBars(all,shape=0,usual=WIDE){
    const seen=all.filter(Boolean);
    if(shape>0){
      const bars=commonBars(all), fitted={x:Math.max(0,1-shape/FRAME)/2,y:Math.max(0,1-FRAME/shape)/2};
      return {x:Math.max(fitted.x,seen.length?bars.x:0),y:Math.max(fitted.y,seen.length?bars.y:0)};
    }
    if(!seen.length) return usual;
    const side=name=>{ const bar=Math.min(...seen.map(bars=>bars[name])); return bar>BAR_MAX?usual[name]:bar>.01?bar+BAR_EDGE:0 };
    return {x:side('x'),y:side('y')};
  }
  // Where a picture of this shape (width / height) goes so that its part without bars covers a w x h screen; what does
  // not fit is cut off.
  function coverBox(bars,w,h,shape=FRAME){
    const width=Math.ceil(Math.max(w/(1-2*bars.x),h*shape/(1-2*bars.y)))+2, height=Math.ceil(width/shape);
    return {x:Math.round((w-width)/2),y:Math.round((h-height)/2),w:width,h:height};
  }
  // The largest screen a picture `pixels` wide covers without being stretched, on a display with this density.
  function largest(bars,pixels,shape=FRAME,density=1){
    const width=pixels/density-3;   // coverBox rounds up
    return {w:Math.max(0,Math.floor(width*(1-2*bars.x))),h:Math.max(0,Math.floor(width/shape*(1-2*bars.y)))};
  }
  // How wide a stream of so many lines would be as a 4:3 picture with the whole video fitted inside. `shape` is the
  // video's own; when it is not known its bars tell: above and below, a 16:9 video or a wider one.
  function streamWidth(lines,bars,shape=0){
    const own=shape||(bars.y>.01?Math.max(16/9,FRAME/(1-2*bars.y)):FRAME*(1-2*bars.x)), long=lines*16/9;
    const width=own>=1?Math.min(long,lines*own):Math.min(long,lines/own)*own;
    return Math.max(width,width/own*FRAME);
  }
  const density=()=>Math.max(1,globalThis.devicePixelRatio||1);
  const covers=(limit,rect)=>limit.w>=rect.w&&limit.h>=rect.h;
  const stillLimit=screen=>screen.poster?.naturalWidth>0?largest(screen.posterBars,screen.poster.naturalWidth,screen.posterShape,density()):null;
  // Before a video is measured it counts as 4:3, the narrowest stream of its lines but for upright ones.
  const videoLimit=screen=>largest(screen.bars,streamWidth(screen.lines??ENOUGH,screen.measured?screen.bars:{x:0,y:0},screen.shape),FRAME,density());
  const limitOf=screen=>!screen.video?null:screen.moving?videoLimit(screen):stillLimit(screen);
  function readBars(image){
    try{
      const canvas=document.createElement('canvas'), width=canvas.width=240, height=canvas.height=180;
      const context=canvas.getContext?.('2d',{willReadFrequently:true});
      if(!context) return null;
      context.drawImage(image,0,0,width,height);
      return barsOf(context.getImageData(0,0,width,height).data,width,height);
    }catch{ return null }
  }
  // One of YouTube's stills; done(image) once it is there, done(null) when there is none.
  function still(name,id,done){
    const image=make('img');
    image.crossOrigin='anonymous';   // i.ytimg.com allows it; without it the pixels cannot be read
    image.setAttribute('alt',''); image.setAttribute('decoding','async'); image.setAttribute('referrerpolicy','no-referrer');
    image.onload=()=>done(image.naturalWidth<=NO_STILL?null:image); image.onerror=()=>done(null);
    image.setAttribute('src','https://i.ytimg.com/vi/'+id+'/'+name+'.jpg');
    return image;
  }
  // #504: the stills of a video are loaded and read once per video, into `ready`, and the next track's while the track
  // before it plays (refresh), so its screens show their pictures in the same frame as its title. An entry:
  // {poster: undefined while loading, null when there is none, else {image, shape, bars}; measured: undefined while
  // loading, else {shape, bars}}. What comes later is handed to the screens on show that carry the video.
  const READY_MAX=8;
  const PREPARE_AFTER_S=4;          // the next track's stills wait until the track on show has played this long, so
                                    // reading them does not fall into the frames of the change that brought it
  function prepare(id){
    let entry=ready.get(id);
    if(entry){ ready.delete(id); ready.set(id,entry); return entry }   // the newest go last
    entry={poster:undefined,measured:undefined};
    ready.set(id,entry);
    while(ready.size>READY_MAX) ready.delete(ready.keys().next().value);
    findPoster(id,entry); measure(id,entry);
    return entry;
  }
  function deliver(id,entry){
    for(const screen of Object.values(shown?.screens??{})){
      if(screen.video?.id!==id) continue;
      const {poster,measured}=take(screen,entry);
      if(measured){ fit(screen); reveal(screen) }
      if(poster||measured) settle();
    }
  }
  // Put what is known of the video's stills into its screen; says what it added.
  function take(screen,entry){
    const added={poster:false,measured:false};
    if(entry.poster!==undefined&&!screen.stilled){
      screen.stilled=added.poster=true;
      if(!entry.poster) screen.bare=true;
      else{
        let image=entry.poster.image;
        if(image.isConnected){   // another screen shows it: a copy, which the browser has in its memory
          image=image.cloneNode();
          image.onload=()=>{ if(screen.poster===image) settle() };
        }
        screen.posterShape=entry.poster.shape; screen.posterBars=entry.poster.bars;
        image.className='screen-poster'; image.hidden=true;   // until its screen is small enough for it (fit)
        screen.poster=image; screen.body.insertBefore(image,screen.body.children[0]||null);
      }
    }
    if(entry.measured&&!screen.measured){
      screen.shape=entry.measured.shape; screen.bars=entry.measured.bars; screen.measured=added.measured=true;
    }
    return added;
  }
  // Three frames from the video itself, and one in the video's own shape (some videos lack it). Its cover picture may have
  // another shape than the video and is measured alone. The video is shown after that.
  function measure(id,entry){
    const seen=[];
    let shape=0, waiting=4;
    const answered=()=>{
      if(--waiting) return;
      entry.measured={shape,bars:commonBars(seen,shape)};
      deliver(id,entry);
    };
    for(const name of ['hq1','hq2','hq3']) still(name,id,image=>{ seen.push(image&&readBars(image)); answered() });
    still('oar1',id,image=>{ if(image?.naturalHeight) shape=image.naturalWidth/image.naturalHeight; answered() });
  }
  // The sharpest still there is.
  function findPoster(id,entry,at=0){
    if(at>=STILLS.length){ entry.poster=null; return deliver(id,entry) }
    still(STILLS[at],id,image=>{
      if(!image) return findPoster(id,entry,at+1);
      const shape=image.naturalWidth/image.naturalHeight||FRAME;
      entry.poster={image,shape,bars:commonBars([readBars(image)],0,shape<1.5?WIDE:{x:0,y:0})};
      deliver(id,entry);
    });
  }
  // Whether the video takes the still's place: it plays, its bars are known, no glide is under way (the measured size
  // waits for its end, see fit), and its stream is sharp enough for its screen. YouTube starts low and climbs within
  // seconds; a video that stays low is shown smaller, unless it is hardly a picture and the still is better.
  function reveal(screen){
    if(!screen.frame||screen.glide||screen.plays==null||!screen.rect) return;
    const waited=now()-screen.plays, sharp=videoLimit(screen), still=stillLimit(screen), lines=screen.lines??ENOUGH;
    const some=covers(sharp,SMALLEST), best=lines>=ENOUGH||!still||sharp.w>=still.w;
    if(!screen.moving){
      if(!screen.measured&&waited<=MEASURE_WAIT) return;
      if(waited>SHARP_WAIT&&!some&&!screen.poor){ screen.poor=true; settle() }
      const enough=waited>SHARP_WAIT?best&&some:screen.lines!=null&&lines>=ENOUGH&&covers(sharp,screen.rect);
      if(!enough||!keeps(screen)) return;
      screen.moving=true;
    }else if(!best||!some||!keeps(screen)){ screen.moving=false; screen.plays=now() }   // it dropped: the still again, and another wait
    settle();
  }
  // Whether the video as it is now would have a screen at all: in a card with room for one, a small one gives it to a
  // text (arrange), and then the still would take it back.
  function keeps(screen){
    const was=screen.moving; screen.moving=true;
    const kept=!!shown?.size&&!!arrange(host.position(),shown.size).rects[screen.name];
    screen.moving=was; return kept;
  }
  // A picture came, or a stream became sharper or less sharp: the screens find their places again when that changes them.
  function settle(){
    if(!shown?.size||Object.values(shown.screens).some(screen=>screen.glide)) return;   // else at the glide's end
    const {rects}=arrange(host.position(),shown.size);
    if(Object.values(shown.screens).some(screen=>!same(rects[screen.name]??null,screen.rect??null))){ shown.changed=true; place(host.position(),true) }
    else for(const screen of Object.values(shown.screens)) if(screen.video) fit(screen);
  }
  // YouTube's player is as large as its screen is when it is the large one, and at least PLAYER_WIDTH, and it is scaled
  // down to its screen: so the stream is sharp, and a change of the large screen does not make YouTube start again.
  function playerWidth(screen){
    const {w,h}=shown?.size??screen.rect, large=layout(Object.keys(shown?.screens??{}),screen.name,w,h)[screen.name]??screen.rect;
    return Math.max(Math.ceil(PLAYER_WIDTH/density()),coverBox(screen.bars,large.w,large.h).w,coverBox(screen.bars,screen.rect.w,screen.rect.h).w);
  }
  // Put the still and the video of a screen in place; with `from`, its size before a glide, they glide along with it, so
  // the screen stays covered on the way. A change that comes during the glide waits for its end. What would be stretched
  // is not shown.
  function fit(screen,from=null){
    if(!screen.rect) return;
    if(from) screen.from=from; else if(!screen.glide) screen.from=null;
    const {w,h}=screen.rect, sharp=limit=>covers(limit,screen.rect)&&(!screen.from||covers(limit,screen.from));
    if(screen.poster) screen.poster.hidden=!sharp(stillLimit(screen)??{w:0,h:0});
    if(screen.moving&&sharp(videoLimit(screen))){ screen.node.dataset.playing=''; record(screen,'shown') }
    else delete screen.node.dataset.playing;
    for(const node of [screen.poster,screen.frame]){
      if(!node||screen.glide&&!from&&node.style.width) continue;
      const video=node===screen.frame, bars=video?screen.bars:screen.posterBars, shape=video?FRAME:screen.posterShape;
      const box=coverBox(bars,w,h,shape), width=video?playerWidth(screen):box.w, scale=box.w/width;
      Object.assign(node.style,{left:box.x+'px',top:box.y+'px',width:width+'px',height:(video?Math.ceil(width/shape):box.h)+'px',
        transformOrigin:'0 0',transform:`scale(${scale})`});
      if(!from) continue;
      const old=coverBox(bars,from.w,from.h,shape);
      node.animate?.([{transform:`translate(${old.x-box.x}px,${old.y-box.y}px) scale(${old.w/width})`},
        {transform:`translate(0px,0px) scale(${scale})`}],GLIDE);
    }
  }
  function command(frame,what){
    try{ frame.contentWindow?.postMessage({video:what},videoOrigin()) }catch{}
  }
  // What a /video frame reports: it plays (show it), how sharp its stream is, or that it cannot play (keep the still
  // picture and drop the frame).
  function heard(event){
    if(event?.origin!==videoOrigin()||typeof event.data?.video!=='string') return;
    if(heardWarm(event)) return;
    if(!shown) return;
    const screen=Object.values(shown.screens).find(each=>each.frame&&each.frame.contentWindow===event.source);
    if(!screen) return;
    if(event.data.video==='ready'){ screen.sent=null; if(screen.times) screen.times.ready??=now() }   // tell the new player whether to play on the next tick
    else if(event.data.video==='playing'){ screen.plays??=now(); if(screen.times) screen.times.playing??=now(); reveal(screen) }
    else if(event.data.video==='quality'){
      if(Object.hasOwn(LINES,String(event.data.quality))){ screen.lines=LINES[event.data.quality]; fit(screen); reveal(screen) }
    }
    else if(event.data.video==='error'){ screen.failed=true; dropFrame(screen); settle() }
  }
  function dropFrame(screen){
    if(screen.frame) record(screen);
    screen.frame?.remove(); screen.frame=screen.sent=screen.plays=screen.lines=null; screen.moving=false; delete screen.node.dataset.playing;
  }
  // One line in the worker's log per frame (#497): which frame of its screen it is, when it was made after the screen
  // was built, how long YouTube took to be ready and to play, and when the video took its still's place (ended 'shown')
  // or the frame went before that: 'failed' (YouTube cannot play it), 'poor' (found too poor while this frame lived),
  // or 'left' (the track, the screen or the block's version went).
  function record(screen,ended=screen.failed?'failed':screen.poor&&!screen.times?.poorBefore?'poor':'left'){
    const times=screen.times;
    if(!times||times.logged) return;
    times.logged=true;
    const after=at=>Number.isFinite(at)?Math.round(at-times.made):null;
    try{ host.record?.({kind:'video',v:screen.track,screen:screen.name,ended,frame:times.frame,at_s:Math.round(screen.builtAt??0),
      made_ms:Math.round(times.made-(screen.built??times.made)),ready_ms:after(times.ready),playing_ms:after(times.playing),
      end_ms:after(now()),lines:screen.lines??null}) }catch{}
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
    screen.bars=screen.posterBars=WIDE; screen.posterShape=FRAME; screen.poster=screen.lines=null;
    const caption=make('div','screen-caption'); caption.textContent=part.title||'';
    screen.body.appendChild(caption);
    screen.frame=null;
    take(screen,prepare(part.id));   // a prepared video's stills are there at once
  }
  // ---- the next track's video frames, made while the track before it plays (#500) ----
  // A YouTube player takes ~0.9 s to be ready and ~2 s to play (the owner's window, 2027-01-02), and making two of them
  // at a change of track fell into the frames of the change (#576). So the next track's frames are made in a holder out
  // of sight once its media are known, wait paused at its start, and are moved into its screens at the change with
  // moveBefore, which keeps a frame running (a plain insert would load it again). Without moveBefore nothing is made.
  const WARM_MAX=2;
  const warm=new Map();   // 'clip:<id>' -> {frame, made, ready, lines}
  let holder=null;
  const canMove=()=>typeof Element!=='undefined'&&typeof Element.prototype?.moveBefore==='function';
  function warmHolder(){
    if(holder?.parentNode) return holder;
    holder=make('div','screen-warm');
    holder.setAttribute('aria-hidden','true');
    // Out of sight and out of the layout.
    Object.assign(holder.style,{position:'fixed',left:'-20000px',top:'0px',overflow:'hidden',pointerEvents:'none'});
    document.body.appendChild(holder);
    return holder;
  }
  function unwarm(key){ const entry=warm.get(key); if(!entry) return; warm.delete(key); entry.frame.remove() }
  // Keeps the frames of these videos ({name, id} of the track shown as next) and drops the others.
  function warmUp(videos){
    const wanted=new Set(videos.map(({name,id})=>name+':'+id));
    for(const key of [...warm.keys()]) if(!wanted.has(key)) unwarm(key);
    if(!canMove()||host.reducedMotion()||document.visibilityState==='hidden'||!shown?.size) return;   // no stage: no screens to move into
    for(const {name,id} of videos){
      const key=name+':'+id, url=embedUrl(id,0);
      if(warm.has(key)||!url||warm.size>=WARM_MAX) continue;
      const frame=make('iframe','screen-frame');
      frame.setAttribute('src',url);
      frame.setAttribute('title',LABEL[name]+': next track');
      frame.setAttribute('allow','autoplay; encrypted-media');
      frame.setAttribute('tabindex','-1');
      // As large as a screen's player is at least (playerWidth): YouTube picks its stream by the player's size, and a
      // small one would start blurred and climb after the change.
      const width=Math.ceil(PLAYER_WIDTH/density());
      Object.assign(frame.style,{position:'absolute',left:'0px',top:'0px',width:width+'px',height:Math.ceil(width/FRAME)+'px'});
      warm.set(key,{frame,made:now(),ready:null,lines:null});
      warmHolder().appendChild(frame);
    }
  }
  // What a waiting frame says: it stays paused until its track comes.
  function heardWarm(event){
    const entry=event.source?[...warm.values()].find(each=>each.frame.contentWindow===event.source):null;
    if(!entry) return false;
    const what=event.data.video;
    if(what==='ready'){ entry.ready??=now(); command(entry.frame,'pause') }
    else if(what==='playing') command(entry.frame,'pause');   // YouTube starts it by itself (autoplay)
    else if(what==='quality'&&Object.hasOwn(LINES,String(event.data.quality))) entry.lines=LINES[event.data.quality];
    else if(what==='error'){ for(const [key,each] of warm) if(each===entry) unwarm(key) }
    return true;
  }
  // The waiting frame of this screen's video, moved into it; null when there is none.
  function adopt(screen,before){
    const key=screen.name+':'+screen.video.id, entry=warm.get(key);
    if(!entry||!canMove()) return null;
    warm.delete(key);
    try{ screen.body.moveBefore(entry.frame,before) }catch{ entry.frame.remove(); return null }
    entry.frame.setAttribute('title',LABEL[screen.name]+': '+(screen.video.title||'video'));
    screen.lines=entry.lines;
    return entry;
  }
  // The player is made once the screen is big enough to see it, the window is shown, and motion is welcome.
  function placeFrame(screen,rect,from){
    const wanted=!screen.failed&&!host.reducedMotion()&&document.visibilityState!=='hidden'&&rect.w>=120&&rect.h>=50;
    const before=()=>screen.body.children[screen.poster?1:0]||null;
    // The track's clip follows the song: a waiting frame is taken only at the song's start.
    const waited=wanted&&!screen.frame&&(screen.name!=='clip'||host.position()<1)?adopt(screen,before()):null;
    if(waited){
      const at=now();
      screen.frame=waited.frame; screen.sent=null;   // the next tick tells it to play
      screen.times={frame:(screen.times?.frame??0)+1,made:at,ready:waited.ready===null?null:at,playing:null,logged:false,
        poorBefore:!!screen.poor};
    }
    if(wanted&&!screen.frame){
      const url=embedUrl(screen.video.id,screen.name==='clip'?host.position():0);
      if(url){
        const frame=make('iframe','screen-frame');
        frame.setAttribute('src',url);
        frame.setAttribute('title',LABEL[screen.name]+': '+(screen.video.title||'video'));
        frame.setAttribute('allow','autoplay; encrypted-media');
        frame.setAttribute('tabindex','-1');
        screen.frame=frame; screen.sent=null;
        screen.times={frame:(screen.times?.frame??0)+1,made:now(),ready:null,playing:null,logged:false,poorBefore:!!screen.poor};
        screen.body.insertBefore(frame,before());
      }
    }
    fit(screen,from);
  }
  function fillLyrics(screen,data){
    screen.lines=linesOf(data); screen.timed=timedOf(data);
    screen.credit=data.lyrics?.credit||data.lyrics?.source||'';
    screen.drawn=null;
  }
  // The whole text in columns, a page at a time: the page with the current line, or without timings the page by the
  // share of the song that has passed.
  function drawSheet(screen,i,share,width,height){
    const lines=screen.lines, double=!screen.timed&&width>=300&&lines.some(line=>line.ru);
    const columns=Math.max(1,Math.floor(width/230)), rows=Math.max(1,Math.floor((height-36)/(double?34:18))), per=columns*rows;
    const page=screen.timed?Math.floor(Math.max(0,i)/per):Math.min(Math.ceil(lines.length/per)-1,Math.floor(share*lines.length/per));
    const sheet=make('div','sheet');
    for(let c=0;c<columns;c++){
      const column=make('div','sheet-column');
      for(let k=page*per+c*rows;k<Math.min(lines.length,page*per+(c+1)*rows);k++){
        const row=make('div','sheet-line'); row.textContent=lines[k].text;
        if(screen.timed&&k===i) row.dataset.now='';
        column.appendChild(row);
        if(double){ const ru=make('div','sheet-line'); ru.dataset.ru=''; ru.textContent=lines[k].ru||' '; column.appendChild(ru) }
      }
      sheet.appendChild(column);
    }
    return sheet;
  }
  function drawLyrics(screen,t,focused){
    const lines=screen.lines, i=screen.timed?lineAt(t,lines):-1, {w,h}=screen.rect;
    const line=lines[i], gap=screen.timed&&(!line||t>line.end+1.5);
    const j=line&&!gap?wordAt(t,line):-1;
    const length=Number(host.cur()?.duration_s), share=screen.timed||!(length>0)?0:Math.min(1,Math.floor(100*t/length)/100);
    const signature=[focused,i,j,gap,share,w,h].join(' ');
    if(screen.drawn===signature) return;
    screen.drawn=signature;
    const body=screen.body; body.textContent='';
    if(!screen.timed) body.appendChild(drawSheet(screen,-1,share,w-24,h));
    else if(!focused){
      // Small: one word at a time, large, in one place (RSVP), the Russian line under it.
      const box=make('div','lyrics-word');
      const word=make('div','rsvp');
      const words=Array.isArray(line?.words)?line.words:[];
      word.textContent=gap?(lines[i+1]?.text.split(/\s+/)[0]||'♪'):(words[j]?.text??words[0]?.text??line?.text??'♪');
      if(gap) word.dataset.upcoming='';
      box.appendChild(word);
      const ru=make('div','lyric-ru'); ru.textContent=gap?'':(line?.ru||'');
      if(ru.textContent) box.appendChild(ru);
      body.appendChild(box);
      return;
    }else{
      const box=make('div','lyrics');
      const from=Math.max(0,(i<0?0:i)-1), to=Math.min(lines.length,(i<0?0:i)+3);
      for(let k=from;k<to;k++){
        const each=lines[k], row=make('div','lyric-line');
        if(k===i&&!gap){
          row.dataset.now='';
          const words=Array.isArray(each.words)&&each.words.length?each.words:[{text:each.text}];
          words.forEach((word,n)=>{
            const span=make('span','lyric-word'); span.textContent=word.text+(n<words.length-1?' ':'');
            if(n<j) span.dataset.sung=''; else if(n===j) span.dataset.now='';
            row.appendChild(span);
          });
        }else{
          row.textContent=each.text;
          if(k<=i) row.dataset.past='';
        }
        box.appendChild(row);
        if(k===i&&!gap&&each.ru){ const ru=make('div','lyric-ru'); ru.dataset.now=''; ru.textContent=each.ru; box.appendChild(ru) }
      }
      body.appendChild(box);
      if(w>=600&&h>=120){ box.dataset.beside=''; body.appendChild(drawSheet(screen,i,0,w*.42,h)) }
    }
    if(screen.credit){ const credit=make('div','screen-credit'); credit.textContent=screen.credit; body.appendChild(credit) }
  }
  function fillGenius(screen,data){
    screen.notes=notesOf(data); screen.lines=linesOf(data); screen.timed=timedOf(data);
    screen.about=String(data.genius?.about_ru||data.genius?.about||'').trim();
    screen.drawn=null;
  }
  // The note on the line just sung (or the last one before it); before any note, the song's description.
  // Without line times the notes go by the share of the song that has passed.
  function noteAt(t,screen){
    if(!screen.timed&&screen.notes.length){
      const length=Number(host.cur()?.duration_s), share=length>0?Math.min(1,Math.max(0,t/length)):0;
      return screen.notes[Math.min(screen.notes.length-1,Math.floor(share*screen.notes.length))];
    }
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
    const note=noteAt(t,screen), {w,h}=screen.rect;
    const signature=[focused,note?screen.notes.indexOf(note):-1,w,h].join(' ');
    if(screen.drawn===signature) return;
    screen.drawn=signature;
    const body=screen.body; body.textContent='';
    const box=make('div','genius'); body.appendChild(box);
    let room=h-(focused?40:26);   // less the paddings
    if(note?.fragment){
      const quote=make('div','genius-fragment'); quote.textContent='«'+String(note.fragment).trim()+'»';
      box.appendChild(quote); room-=(quote.offsetHeight||0)+(focused?8:3);
    }
    // Whole lines only: the rows that fit, the last one with an ellipsis. The sizes are those of .genius-note.
    const size=focused?Math.min(15,Math.max(11,h*.055)):11, rows=Math.floor(room/(size*1.4));
    if(rows>0||!note?.fragment){
      const text=make('div','genius-note'); text.textContent=note?note.ru||note.text:screen.about;
      text.style.webkitLineClamp=String(Math.max(1,rows)); box.appendChild(text);
    }
    if(focused){ const credit=make('div','screen-credit'); credit.textContent='Genius'; body.appendChild(credit) }
  }

  // ---- the stage ----
  function stageSize(){
    const box=$('track-screens').getBoundingClientRect?.();
    return box?{w:Math.round(box.width),h:Math.round(box.height)}:{w:0,h:0};
  }
  function clear(){
    const stage=$('track-screens');
    for(const screen of Object.values(shown?.screens||{})){ if(screen.frame) record(screen); screen.node.remove() }
    stage.textContent='';
    delete $('track-current').dataset.screens;
    shown=null;
  }
  const same=(a,b)=>a===b||JSON.stringify(a)===JSON.stringify(b);
  // Show this data. The worker finds the parts one by one: a screen whose part stayed the same is kept as it is, so a
  // playing video goes on while the rest is still being looked for.
  function build(key,data){
    if(shown?.key!==key) clear();
    const old=shown?.screens??{}, before=shown?.data, screens={};
    for(const name of present(data)){
      let screen=old[name];
      if(screen?.video&&screen.video.id!==data[name].id){ dropFrame(screen); screen.node.remove(); screen=null }
      const fresh=!screen;
      if(fresh){ screen=buildScreen(name); screen.name=name; screen.track=key; screen.built=now(); screen.builtAt=host.position() }
      if(name==='clip'||name==='live'){ if(fresh) fillVideo(screen,videoOf(data[name])) }
      else if(name==='lyrics'){ if(fresh||!same(before.lyrics,data.lyrics)) fillLyrics(screen,data) }
      else if(fresh||!same(before.genius,data.genius)||!same(before.lyrics,data.lyrics)) fillGenius(screen,data);
      screens[name]=screen;
    }
    for(const [name,screen] of Object.entries(old)) if(!screens[name]){ dropFrame(screen); screen.node.remove() }
    const changed=!!shown&&!same(Object.keys(old),Object.keys(screens));
    shown={key,data,screens,focus:shown?.focus??null,size:shown?.size??null,changed};
  }
  function hide(screen){ if(screen.video) dropFrame(screen); screen.node.remove(); screen.rect=screen.glide=null }
  // Put every screen in its place. A new focus or a new screen moves the others to their new places over 0.6 s.
  function arrange(t,size){
    const limits={};
    // A video whose still is too small for any screen, or that has none, keeps a small one until it is known that the
    // video itself cannot fill that either (`poor`), cannot play, or is not wanted.
    const names=Object.keys(shown.screens).filter(name=>{
      const screen=shown.screens[name], limit=limitOf(screen);
      if(!screen.video||(limit?covers(limit,SMALLEST):!screen.bare)){ if(limit) limits[name]=limit; return true }
      limits[name]=SMALLEST;
      return !screen.failed&&!screen.poor&&!host.reducedMotion();
    });
    let focus=(host.reducedMotion()?(names.includes('lyrics')?'lyrics':names[0]):focusAt(t,shown.data,names))??null;
    let rects=layout(names,focus,size.w,size.h,limits);
    // A card with room for one screen does not stay mostly empty around a small picture while there is a text to show.
    const alone=Object.values(rects), text=['lyrics','genius'].find(name=>names.includes(name));
    if(text&&alone.length===1&&limits[focus]&&alone[0].w*alone[0].h<size.w*size.h/2){ focus=text; rects=layout(names,focus,size.w,size.h,limits) }
    return {focus,rects};
  }
  function place(t,force){
    const row=$('track-current');
    row.dataset.screens='';   // the stage takes the cover's room; measured, and given back when it is too small
    const size=stageSize();
    const {focus,rects}=arrange(t,size);
    if(size.w<200||size.h<110||!focus){
      delete row.dataset.screens;
      for(const screen of Object.values(shown.screens)) hide(screen);
      shown.focus=null; shown.size=null; return;
    }
    if(!force&&focus===shown.focus&&shown.size?.w===size.w&&shown.size?.h===size.h&&shown.density===density()) return;
    const animate=shown.focus&&(focus!==shown.focus||shown.changed)&&!host.reducedMotion();
    const stage=$('track-screens');
    shown.size=size; shown.density=density();
    for(const name of Object.keys(shown.screens)){
      const screen=shown.screens[name], rect=rects[name], before=screen.rect;
      if(!rect){ hide(screen); continue }
      if(screen.node.parentNode!==stage) stage.appendChild(screen.node);
      const focused=name===focus;
      screen.node.dataset.focus=String(focused);
      Object.assign(screen.node.style,{left:rect.x+'px',top:rect.y+'px',width:rect.w+'px',height:rect.h+'px'});
      const glide=animate&&before&&screen.node.animate?.([
        {left:before.x+'px',top:before.y+'px',width:before.w+'px',height:before.h+'px'},
        {left:rect.x+'px',top:rect.y+'px',width:rect.w+'px',height:rect.h+'px'}],GLIDE);
      screen.rect=rect; screen.drawn=null;
      if(glide){
        screen.glide=glide;
        // Text is measured again in the settled screen, and a picture takes its last size.
        glide.onfinish=()=>{ screen.drawn=null; if(screen.glide===glide){ screen.glide=null; fit(screen); reveal(screen); settle() } };
      }
      if(screen.video) placeFrame(screen,rect,glide?before:null);
    }
    shown.focus=focus; shown.changed=false;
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
        if(!screen.moving) reveal(screen);
        // The video plays while the song is heard and the window is shown, and waits while it is not.
        const play=host.playing()&&document.visibilityState!=='hidden';
        if(screen.sent!==play){ command(screen.frame,play?'play':'pause'); screen.sent=play; screen.told=now() }
        if(play&&screen.plays==null&&!screen.poor&&now()-screen.told>SILENT_WAIT){ screen.poor=true; settle() }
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
    const params={v:track.videoId??key,artist:track.artists||'',title:track.title||''};
    if(Number.isFinite(track.duration_s)) params.duration=track.duration_s;
    const query=Object.entries(params).map(([name,value])=>name+'='+encodeURIComponent(value)).join('&');
    try{
      const data=await host.api('/api/track-media?'+query);
      if(disposed||!data||typeof data!=='object'||same(media.get(key),data)) return;
      const current=keyOf(host.cur());
      media.delete(key); media.set(key,data);
      for(const old of [...media.keys()]) if(media.size>6&&old!==current) media.delete(old);
      if(current===key) render();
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
  // The page calls this twice a second: the current track first, then the next one, so its media are ready. A track is
  // asked about when it is new, and then every ASK_EVERY while the worker still looks for something. One question at a
  // time: a browser opens six connections to the worker, and a slow worker must not have them all held by questions
  // while the next track's sound waits. The next track's video stills are loaded once its media are known and the track
  // on show has played PREPARE_AFTER_S (#504); they come from YouTube's picture server, not the worker, so they hold
  // none of its connections.
  async function refresh(){
    if(host.quiet) return;
    const track=host.cur(), next=host.next(), coming=next&&keyOf(next)!==keyOf(track)&&host.position()>=PREPARE_AFTER_S?media.get(keyOf(next)):null;
    for(const name of ['clip','live']){ const video=videoOf(coming?.[name]); if(video&&!ready.has(video.id)) prepare(video.id) }
    // Its video frames wait ready too, unless it starts part way in (a skip burst), where its clip would not match.
    // Before it is known (the first seconds of a track), the frames made for the track now on show wait for its screens.
    if(coming) warmUp(next.start_fraction>0?[]:['clip','live'].map(name=>({name,id:videoOf(coming[name])?.id})).filter(v=>v.id));
    if(now()-asking<ANSWER_WAIT||now()<missingUntil) return;
    const wanted=track&&due(track)?track:next&&!media.has(keyOf(next))&&due(next)?next:null;
    if(!wanted) return;
    const mine=asking=now();
    try{ await ask(wanted) }finally{ if(asking===mine) asking=-Infinity }
  }
  function dispose(){ disposed=true; clear(); for(const key of [...warm.keys()]) unwarm(key); holder?.remove(); holder=null }
  return {render, refresh, tick:draw, heard, dispose, remounted(){ disposed=false; render() },
    state:()=>({media:Object.fromEntries(media)}),
    focusAt, layout, lineAt, wordAt, embedUrl, present, barsOf, commonBars, coverBox, largest, streamWidth, noteAt:(t,data)=>noteAt(t,{notes:notesOf(data),lines:linesOf(data),
      timed:timedOf(data),about:String(data?.genius?.about_ru||data?.genius?.about||'').trim()}),
    shownFocus:()=>shown?.focus??null};
}
