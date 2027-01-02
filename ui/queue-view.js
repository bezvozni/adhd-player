// UI block: the queue view — the timeline chart with its track cards, and the same queue as a vertical list when
// the window is tall and narrow. One block, because the two layouts share the cards and their nodes.
// See ui/README.md for what a block is.
//
// The view's state (the nodes per track, the drawn timeline, the zoom, list mode) stays with the page and comes in
// as host.chartNodes and host.view, so a new version of this file carries on from the same state. host.cur(),
// host.X(), host.B() and host.selection() read the page's current track, playback backends and selection.
export function mount(host){
  const {$, chartNodes, view, TIMELINE_PX_PER_SECOND, choiceReasons, fit, formatClock, platformName, provenanceEntries, provenanceText,
         queueKey, stakePoints, stakeText, trackComponents, visibleQueue}=host;
  const TRACK_COLORS=['#8cbed2','#d6ab82','#abc48e','#baa8dc','#d99fa8','#d1c886','#8fccc0','#a4b0de'];
  const trackTheme=platform=>['youtube','spotify','soundcloud','tiktok'].includes(platform)?platform:'';
  function renderTrackMarks(box,groups){
    const key=JSON.stringify(groups);
    if(box.dataset.marks===key&&box.children.length) return;
    box.dataset.marks=key;
    box.textContent='';
    const paths={youtube:'M2 4h12v8H2z M7 6l3 2-3 2z',spotify:'M2 5q6-3 12 1 M3 8q5-2 10 1 M4 11q4-2 8 1',
      soundcloud:'M1 10v2 M3 8v4 M5 6v6 M7 4a4 4 0 0 1 6 3 2.5 2.5 0 0 1 0 5H7z',
      tiktok:'M8 3v8a2.5 2.5 0 1 1-2.5-2.5 M8 3q1 4 5 4', audio:'M2 10V8a6 6 0 0 1 12 0v2 M2 9h3v5H2z M11 9h3v5h-3z',
      search:'M11 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0z M10 10l4 4',playlist:'M2 4h12 M2 8h9 M2 12h6',
      recommendations:'M8 1l1.5 4.5L14 7l-4.5 1.5L8 13l-1.5-4.5L2 7l4.5-1.5z',
      other:'M4 8h.1 M8 8h.1 M12 8h.1'};
    for(const [icons,label] of groups){
      const mark=document.createElement('span');mark.className='track-mark';
      mark.setAttribute('role','img');mark.setAttribute('aria-label',label);mark.setAttribute('title',label);
      for(const name of icons){
        const icon=document.createElementNS('http://www.w3.org/2000/svg','svg');
        icon.setAttribute('viewBox','0 0 16 16');icon.setAttribute('aria-hidden','true');icon.setAttribute('data-mark',name||'other');
        const path=document.createElementNS('http://www.w3.org/2000/svg','path');
        path.setAttribute('d',paths[name]||paths.other);path.setAttribute('fill','none');path.setAttribute('stroke','currentColor');
        path.setAttribute('stroke-width','1.4');path.setAttribute('stroke-linejoin','round');path.setAttribute('stroke-linecap','round');
        icon.appendChild(path);mark.appendChild(icon);
      }
      box.appendChild(mark);
    }
  }
  function trackOriginMarks(track){
    const groups=new Map();
    for(const entry of provenanceEntries(track)){
      const kind=['home','radio','foryou','related','recommendations'].includes(entry.kind)?'recommendations':
        ['search','playlist'].includes(entry.kind)?entry.kind:'other';
      const icons=[entry.platform,kind], key=icons.join('/');
      const group=groups.get(key);
      if(group) group[1]+='\n'+entry.label;
      else groups.set(key,[icons,entry.label]);
    }
    return [...groups.values()];
  }
  function chartEntries(){
    const current=host.cur()?'q:'+String(queueKey(host.cur())):null, entries=[];
    if(host.cur()) entries.push({...host.cur(),key:current,phase:'current'});
    visibleQueue().forEach(t=>entries.push({...t,key:'q:'+String(queueKey(t)),phase:'queue'}));
    return entries;
  }
  function nextTrackColor(used){
    for(let i=0;;i++){
      const color=TRACK_COLORS[i]??'hsl('+(i*137.508).toFixed(3)+' 47% 67%)';
      if(!used.has(color)){ used.add(color); return color }
    }
  }
  function trackArtwork(track){
    const values=track.artwork_urls||globalThis.playerArtwork?.[track.videoId];
    if(!Array.isArray(values)) return [];
    const hosts=['i.ytimg.com','yt3.googleusercontent.com','lh3.googleusercontent.com','yt3.ggpht.com','i.scdn.co','i1.sndcdn.com'];
    return [...new Set(values.flatMap(value=>{
      try{
        const url=new URL(value);
        return url.protocol==='https:'&&!url.username&&!url.password&&!url.search&&!url.hash&&hosts.includes(url.host)?[url.href]:[];
      }catch{return []}
    }))];
  }
  // The same picture in the largest size its host offers under a known name, or null: YouTube Music gives 60 or 120 px
  // files in its searches and the same address at 544 px elsewhere. The caller falls back to the stored one.
  function sharperArtwork(url){
    const large=url.replace(/^(https:\/\/i\.ytimg\.com\/vi\/[\w-]+\/)(?:\w*default|hq720)\.jpg$/,'$1maxresdefault.jpg')
      .replace(/^(https:\/\/(?:lh3|yt3)\.(?:googleusercontent|ggpht)\.com\/.+)=w(\d+)-h\2(?=-|$)/,(all,start,size)=>size<544?start+'=w544-h544':all)
      .replace(/^(https:\/\/i1\.sndcdn\.com\/.+)-(?:large|t300x300|badge|small|tiny|mini)\.(jpg|png)$/,'$1-t500x500.$2');
    return large===url?null:large;
  }
  function showTrackArtwork(gallery,urls,width,height){
    const count=width<156||height<220?0:Math.min(3,Math.floor(width/144));
    const density=Math.max(1,window.devicePixelRatio||1);
    const visible=urls.slice(0,count), signature=density+' '+visible.join(' ');
    if(gallery.dataset.artwork===signature) return;
    gallery.dataset.artwork=signature;
    gallery.hidden=!visible.length;
    gallery.textContent='';
    for(const url of visible){
      const image=document.createElement('img');
      image.setAttribute('alt','');image.setAttribute('decoding','async');
      image.setAttribute('loading','lazy');image.setAttribute('referrerpolicy','no-referrer');
      let large=sharperArtwork(url);
      const stored=()=>{ if(!large) return false; large=null; image.setAttribute('src',url); return true };
      image.onerror=()=>{
        if(stored()) return;
        image.hidden=true;
        gallery.hidden=[...gallery.children].every(child=>child.hidden);
      };
      image.onload=()=>{
        if(large&&image.naturalWidth<=120&&stored()) return;   // YouTube's grey picture for a still that does not exist
        // A wide one is cut to 4:3 in the docked playlist, at most as large as its own height allows.
        if(image.naturalWidth>image.naturalHeight*1.4){
          image.dataset.wide='';
          image.style.setProperty?.('--sharp-width',Math.min(image.naturalWidth,image.naturalHeight*4/3)/density+'px');
        }
        image.style.maxInlineSize=image.naturalWidth/density+'px';
        image.style.maxBlockSize=image.naturalHeight/density+'px';
      };
      image.setAttribute('src',large||url);
      gallery.appendChild(image);
    }
  }
  // One track card for every track (The owner 2026-12-08: the same blocks in the playlist and on the timeline). The current
  // track's card is the markup in #track-current; buildTrackCard() makes the same structure for the others, inside a
  // button + popover pair so a card that does not fit can still be opened. fillTrackCard() fills either one; the
  // layouts (timeline, playlist) only place and size the cards.
  function buildTrackCard(key){
    const make=(tag,name)=>{const element=document.createElement(tag);element.className=name;return element};
    const row=make('li','track-row'), line=make('div','track-line'), name=make('strong','track-title'),
          artist=make('span','track-artist'), meta=make('div','track-meta'), stake=make('div','track-stake'),
          reasons=make('div','track-reasons'), components=make('div','track-components'), source=make('div','track-origins'),
          details=make('div','track-details'), button=make('button','track-detail-button'),
          info=make('div','track-info'), identity=make('div','track-identity'), secondary=make('div','track-secondary'),
          time=make('div','position'), platforms=make('div','track-media'), gallery=make('div','track-artwork');
    details.id='track-details-'+(++view.trackDetailId);
    button.type='button';
    button.setAttribute('popovertarget',details.id);
    line.appendChild(name); line.appendChild(artist);
    identity.appendChild(line); identity.appendChild(time);
    gallery.hidden=true;
    meta.appendChild(stake); meta.appendChild(reasons); meta.appendChild(components);
    info.appendChild(identity); info.appendChild(gallery);
    secondary.appendChild(meta); secondary.appendChild(platforms); secondary.appendChild(source);
    info.appendChild(secondary);
    details.appendChild(info);
    row.appendChild(button); row.appendChild(details);
    row.dataset.key=key;
    return {row,name,artist,time,meta,stake,reasons,components,platforms,source,details,button,gallery};
  }
  function currentTrackCard(){
    return {row:$('track-current'),stake:$('track-current-stake'),reasons:$('track-current-reasons'),
            components:$('track-current-components'),platforms:$('track-current-media'),source:$('track-current-origins')};
  }
  function fillTrackCard(card,track,border){
    const mediaMarks=[[['audio',track.audio_platform],track.mediaNote]], originMarks=trackOriginMarks(track);
    if(track.platform!==track.audio_platform) mediaMarks.push([[track.platform],'Каталог: '+platformName(track.platform)]);
    card.row.dataset.key=track.key;
    card.row.setAttribute('data-platform',trackTheme(track.platform));
    card.row.style.borderLeftColor=border;
    if(card.details) card.details.style.borderLeftColor=border;
    card.stake.textContent=keepPercent(track)===null?'Ставка '+stakeText(track.bet_score):'Шанс дослушать '+keepPercent(track)+'%';
    card.reasons.textContent=choiceReasons(track);
    card.components.textContent=trackComponents(track);
    renderTrackMarks(card.platforms,mediaMarks);
    renderTrackMarks(card.source,originMarks);
  }
  function renderTrackRow(track,node,duration,media,index){
    const list=$('track-list'), border='var(--platform-accent, '+node.color+')';
    const filled={...track,mediaNote:media};
    if(track.phase==='current'){
      node.row?.remove();
      fillTrackCard(currentTrackCard(),filled,border);
      return;
    }
    if(!node.row) Object.assign(node,buildTrackCard(track.key));
    fillTrackCard(node,filled,border);
    node.name.textContent=track.title||'';
    node.artist.textContent=track.artists||'';
    node.time.textContent=duration==null?'Длительность неизвестна':formatClock(duration);
    node.button.textContent=barText(track)+' · '+(track.title||'Трек');
    if(list.children[index]!==node.row) list.insertBefore(node.row,list.children[index]||null);
  }
  function chartDuration(track){
    const audio=track.phase==='current'?host.X()?.dur():host.B().local.files.get(track.videoId)?.duration;
    return [audio,track.duration_s].find(seconds=>Number.isFinite(seconds)&&seconds>0);
  }
  function chartPosition(track){
    return track?.phase==='current'&&host.cur()&&track.key==='q:'+String(queueKey(host.cur()))
      ? Math.max(0,Math.min(track.seconds,host.X()?.pos()||0)) : 0;
  }
  // M53: one pure rule for the shape a track card can take at a given size (tested on its own).
  //   full      the regular card with all adaptive tiers
  //   row       short and wide: one line, title · artist
  //   vertical  narrow and tall: sideways title · artist
  //   none      too small for readable text: the overflow chip takes over
  function trackCardShape(width,height,{fullWidth=126,fullHeight=92}={}){
    if(width>=fullWidth&&height>=fullHeight) return 'full';
    if(width>=fullWidth&&height>=24) return 'row';
    if(width>=16&&width<fullWidth&&height>=120) return 'vertical';
    return 'none';
  }
  function orientCard(row,shape){
    if(shape==='row'||shape==='vertical') row.dataset.orient=shape; else delete row.dataset.orient;
  }
  // #520 (the owner 2027-01-01: «всё должно плавно работать»): at a track change the card slides from its old height to
  // its new one instead of jumping. Transform only: the card is laid out where it ends from the first frame, so its
  // sizes and the places of its parts within it (its screens, its rows) are measured as they will stand, and the way
  // costs no layout. A card that starts lower than it
  // ends is clipped at the chart's baseline on the way, so it covers nothing under the chart.
  const GLIDE_MS=300;
  function glideCard(row,key,top){
    const last=view.cardPlace; view.cardPlace={key,top,hidden:row.hidden};
    if(!last||last.key===key||last.hidden||row.hidden||!row.animate) return;
    // From where the card is drawn: a glide still under way (a quick second skip, an undo) goes on from its place.
    const progress=view.cardGlide?.playState==='running'?view.cardGlide.effect?.getComputedTiming?.().progress:null;
    const shift=last.top-top+(Number.isFinite(progress)?view.cardGlideShift*(1-progress):0);
    view.cardGlide?.cancel(); view.cardGlide=null;
    if(Math.abs(shift)<3||window.matchMedia?.('(prefers-reduced-motion: reduce)').matches) return;
    view.cardGlideShift=shift;
    const from={transform:`translateY(${shift.toFixed(1)}px)`}, to={transform:'translateY(0px)'};
    if(shift>0){ from.clipPath=`inset(0px 0px ${shift.toFixed(1)}px 0px)`; to.clipPath='inset(0px 0px 0px 0px)' }
    view.cardGlide=row.animate([from,to],{duration:GLIDE_MS,easing:'cubic-bezier(.2,.7,.3,1)'});
  }
  function positionTrackInfo(item, py, right, width, baseline, remainingFraction){
    const {n,phase}=item;
    if(phase==='current'){
      const room=Math.max(0,baseline-py);
      const row=$('track-current'), compact=width<140||room<42;
      const sliver=width<76&&trackCardShape(width,room,{fullWidth:76})==='vertical';
      orientCard(row,sliver?'vertical':null);
      const top=Math.max(0,py);
      row.hidden=(width<76&&!sliver)||room<26;
      glideCard(row,item.key,top);
      row.dataset.compact=String(compact);
      row.style.top=top+'px';
      row.style.width=width+'px';
      row.style.height=room+'px';
      showTrackArtwork($('track-current-artwork'),n.artwork,width,baseline-py);
      row.dataset.hide=width>=420||remainingFraction>=.65?''
        :width>=310||remainingFraction>=.4?'origins'
        :width>=200||remainingFraction>=.18?'origins media'
        :'origins media components';
      return !row.hidden&&!sliver;   // a sideways sliver leaves the bet label above the bar
    }
    const {row,details,button}=n;
    const room=baseline-py;
    // Waiting slivers keep their chip below the chart (it opens the full details); only the short-wide row shape is new here.
    const shape=trackCardShape(width,room);
    const inside=shape==='full'||shape==='row';
    orientCard(row,inside?shape:null);   // a chip below the chart keeps its one height as its bar widens (#517)
    showTrackArtwork(n.gallery,n.artwork,inside?width:0,room);
    if(n.inside!==inside){
      n.inside=inside;
      button.hidden=inside;
      if(inside){ row.setAttribute('data-inside',''); details.removeAttribute('popover') }
      else { row.removeAttribute('data-inside'); details.setAttribute('popover','auto') }
    }
    if(inside){
      row.style.left=(right-width)+'px';
      row.style.top=py+'px';
      row.style.width=width+'px';
      row.style.height=room+'px';
    }else{
      row.style.width='';
      row.style.height='';
    }
    return inside;
  }
  // Playlist mode: no chart, every track as a full card in one column, the current one first. The tray's «Вид окна»
  // can fix either view (#564); in its automatic choice, the owner 2026-12-08, two switches with memory in between:
  //   to the playlist  when the window is as tall as the screen but not as wide (docked at the edge);
  //   to the timeline  when the window is wider than it is tall (full screen, maximized, a strip along the edge);
  //   any other size keeps the mode it has. The page is a little shorter than the window (the exe's title bar,
  //   borders), hence the slack.
  const LIST_CARD_PX=84, LIST_GAP_PX=6, SCREEN_SLACK_PX=48;
  // With no track the card of the current track still says what is going on ("Нет готового трека" and the status
  // line), so it keeps a height at which both lines can be read, and grows to hold the row of the clock, the status
  // and the notice whole when they wrap onto more lines (#112).
  const NO_TRACK_CARD_PX=64;
  // Issue #113: while the status line has text, the card of the current track stops sliding out where the row of the
  // clock and the status ends, so what it says can be read for as long as it stands, late in a track too. That holds
  // for the informational texts as well (playing from the library, a Like, a restored track): they stay until the
  // player clears them, often at the next track. The notice holds no room: it goes with the clock's row, so an old
  // notice does not stop the card on the tracks after it. The floor is measured (a long title wraps to two rows and
  // pushes the status down), and when the row ends lower than a full card the card stands taller than 84 px while
  // the status lasts. LIST_EDGE_PX keeps under the status the 7 px the title has above it. Where nothing can be
  // measured the floor is two rows: 7 px above + a 23.2 px title line + 3 px margin + a 15.9 px clock row, rounded
  // up to 50, + 7 px below.
  const LIST_EDGE_PX=7, LIST_SAYS_PX=57, ONE_COVER_PX=287;
  function listLayout(){
    // The view the listener chose in the tray (#564) wins; 'auto' (an older page hands no choice) follows the shape.
    if(view.displayMode==='timeline') return view.listMode=false;
    if(view.displayMode==='playlist') return view.listMode=true;
    const s=window.screen||{}, w=document.documentElement.clientWidth||innerWidth, h=document.documentElement.clientHeight||innerHeight;
    const tall=!!s.availHeight&&h>=s.availHeight-SCREEN_SLACK_PX, wide=!!s.availWidth&&w>=s.availWidth-SCREEN_SLACK_PX;
    if(tall&&!wide) view.listMode=true;
    else if(w>h) view.listMode=false;
    return view.listMode;
  }
  // Every card keeps one height; a shorter window shows fewer cards (the last ones go). Only when a single card is
  // left and even it does not fit does it shrink, and its container queries simplify it (The owner 2026-12-08).
  function listRoom(){
    const list=$('track-list'), top=list.getBoundingClientRect?.().top||0;
    const below=[...document.querySelectorAll('#player-shell > details')].reduce((h,d)=>h+(d.getBoundingClientRect?.().height||0)+7,0);
    return Math.max(24,(document.documentElement.clientHeight||innerHeight)-top-below-12);
  }
  // The owner 2026-12-08: like the timeline, the current track slides out as it plays: its card loses height in step with the
  // time left, its rows go from the bottom as it shrinks (#112, fitCardRows below), and the cards below move up into
  // the room it frees.
  // Issue #382: the current track's cover and media screens live in its card on the timeline and under the cards in
  // the playlist (player.html #list-stage). Moving them reloads a playing video, so only a change of layout moves them.
  function placeCurrentMedia(list){
    const stage=$('list-stage'), info=$('track-current')?.querySelector?.('.track-info'), art=$('track-current-artwork'), screens=$('track-screens');
    if(!stage||!info||!art||!screens) return;
    if(list&&art.parentNode!==stage){ stage.appendChild(art); stage.appendChild(screens) }
    else if(!list&&art.parentNode!==info){
      const anchor=info.querySelector('.track-secondary');
      info.insertBefore(art,anchor); info.insertBefore(screens,anchor);
    }
  }
  function layoutList(items){
    $('player-shell').dataset.layout='list';
    view.cardPlace=null;   // the docked playlist keeps the card in place: no glide (#520)
    placeCurrentMedia(true);
    view.listState={items};
    items.forEach(({n,phase})=>{
      const row=phase==='current'?$('track-current'):n.row;
      if(phase==='current'){ row.dataset.compact='false'; row.dataset.hide=''; orientCard(row,null) }
      else{
        orientCard(row,'full');
        if(n.inside!==true){ n.inside=true; n.button.hidden=true; row.setAttribute('data-inside',''); n.details.removeAttribute('popover') }
      }
    });
    updateListProgress(true);
  }
  function listCurrentHeight(item){
    if(!item||item.phase!=='current'||!(item.seconds>0)) return 0;
    return Math.max(0,Math.round(LIST_CARD_PX*(1-chartPosition(item)/item.seconds)));
  }
  // Issue #112: the rows of a playlist card, top to bottom (the title and the artist each count as a row, so an artist
  // that wraps onto a line of its own goes before the title does), and where each one ends, measured from the card's
  // top edge. Rows are laid out from the top whatever the card's height, so this does not change as the card shrinks.
  // The title and the artist share two lines at most (player.html clamps them with an ellipsis): a row the clamp
  // shortens ends at the clamp's edge, and one wholly past it is not shown at all (`clamped`). When the clamp
  // shortens the name, its ellipsis stands for the text past it, so the title and the artist are one row: both end
  // where the clamp does and go together, and the ellipsis never stays without the text it shortens. Otherwise the
  // title and the artist end INK_PX below their text's box, at most at the clamp's edge: the tails of g, j, p, q, y
  // and the marks under letters (ș, ţ, ç) are drawn there, and a card that ends at the box would cut them. The rows
  // below are blocks, whose boxes hold their lines whole. The page flip turns the name's line (player.html
  // flipTrack), and a turned line measures larger than it lies, so it is read flat: an !important transform beats the
  // animation's for the reading, in the same task, so nothing is drawn in between.
  const CARD_ROWS='.track-line > *, .position, .track-reasons, .track-components', INK_PX=2;
  function cardRowEnds(row){
    const top=row.getBoundingClientRect?.()?.top;
    if(!Number.isFinite(top)||!row.querySelectorAll) return [];
    const line=row.querySelector?.('.track-line'), turning=!!line?.getAnimations?.().length;
    if(turning) line.style.setProperty('transform','none','important');
    const clamp=line?.getBoundingClientRect?.();
    const rows=[...row.querySelectorAll(CARD_ROWS)].map(element=>({element,box:element.getBoundingClientRect(),
      named:!!(clamp&&clamp.height>0&&element.parentElement?.classList?.contains('track-line'))}));
    if(turning) line.style.removeProperty('transform');
    const shortened=rows.some(({box,named})=>named&&box.height>0&&box.bottom>clamp.bottom+0.5);
    return rows.map(({element,box,named})=>{
      if(!(box.height>0)) return {element,end:0};
      if(named){
        if(box.top>=clamp.bottom-0.5) return {element,end:0,clamped:true};
        return {element,end:(shortened?clamp.bottom:Math.min(box.bottom+INK_PX,clamp.bottom))-top};
      }
      return {element,end:box.bottom-top};
    });
  }
  // A row that ends below the card's bottom edge is marked data-room="none" and hidden as a whole (player.html),
  // instead of being cut by the edge, and so is every row after it: the card reads from the top, so no row shows
  // below one that has gone (an artist on the title's line ends a pixel higher than the title, yet goes with it).
  function fitCardRows(ends,height){
    let gone=false;
    for(const {element,end,clamped} of ends){
      const out=clamped||gone||end>height+0.5;
      if(out&&!clamped) gone=true;
      if(out!==(element.dataset.room==='none')){ if(out) element.dataset.room='none'; else delete element.dataset.room }
    }
  }
  // Where the row of the clock, the status and the notice ends in a card, plus LIST_EDGE_PX, so a card that tall
  // holds the row whole; 0 where nothing can be measured. Its rows are read from the top, so the card's own height
  // does not move them; a hidden card is shown for the reading and hidden again. It sizes the card that says there
  // is no track (#112) and the floor of the current card while the status has text (#113).
  function clockRowRoom(row){
    const hidden=row.hidden;
    if(hidden) row.hidden=false;
    const end=cardRowEnds(row).find(({element})=>element.classList?.contains('position'))?.end;
    if(hidden) row.hidden=true;
    return end>0?Math.ceil(end)+LIST_EDGE_PX:0;
  }
  function updateListProgress(artwork=false){
    if(!view.listState||$('player-shell').dataset.layout!=='list') return;
    const {items}=view.listState, room=listRoom(), current=items[0]?.phase==='current'?items[0]:null;
    const floor=current&&$('status')?.textContent?(clockRowRoom($('track-current'))||LIST_SAYS_PX):0;
    const currentHeight=current?Math.min(room,Math.max(listCurrentHeight(current),floor)):0;
    const noTrackRow=host.cur()?null:$('track-current');   // the card that says there is no track
    const noTrackHeight=noTrackRow?Math.max(NO_TRACK_CARD_PX,clockRowRoom(noTrackRow)):0;
    if(noTrackRow&&noTrackRow.style.height!==noTrackHeight+'px') noTrackRow.style.height=noTrackHeight+'px';
    const noTrack=noTrackRow?noTrackHeight+LIST_GAP_PX:0;
    const rest=room-noTrack-(currentHeight>0?currentHeight+LIST_GAP_PX:0);
    const others=items.length-(current?1:0);
    let fits=Math.max(0,Math.floor((rest+LIST_GAP_PX)/(LIST_CARD_PX+LIST_GAP_PX)));
    // Nothing else fits: one card still shows, smaller (only when the current one has slid out or there is none).
    const squeezed=!fits&&others&&currentHeight===0;
    if(squeezed) fits=1;
    let shownOthers=0;
    const shownCards=[];
    items.forEach((item)=>{
      const {n,phase}=item, row=phase==='current'?$('track-current'):n.row;
      let height, shown;
      if(phase==='current'){ height=currentHeight; shown=height>0 }
      else{ shown=shownOthers<fits; if(shown) shownOthers++; height=squeezed?Math.min(LIST_CARD_PX,rest):LIST_CARD_PX }
      const revealed=shown&&row.hidden;
      row.hidden=!shown;
      const px=height+'px';
      if(row.style.height!==px) Object.assign(row.style,{top:'',left:'',width:'',height:px});
      if(shown&&phase!=='current'&&(artwork||revealed)) showTrackArtwork(n.gallery,n.artwork,320,Math.max(height,LIST_CARD_PX));
      if(shown) shownCards.push([row,height]);
    });
    // The current track's cover is on the stage under the cards (#382): one picture, no taller than the room from the
    // stage's top to the bottom of the shell's content (above the volume scale), measured once every card has its
    // height. ONE_COVER_PX keeps the gallery at one picture.
    if(current){
      const node=$('list-stage'), stage=node?.getBoundingClientRect?.(), shell=$('player-shell');
      const bottom=(shell?.getBoundingClientRect?.().bottom??innerHeight)-(parseFloat(shell&&globalThis.getComputedStyle?.(shell)?.paddingBlockEnd)||0);
      const room=stage?Math.max(0,Math.floor(bottom-stage.top)):0;
      node?.style?.setProperty?.('--stage-room',room+'px');
      showTrackArtwork($('track-current-artwork'),current.n.artwork,stage?Math.min(stage.width,ONE_COVER_PX):320,room);
    }
    // With no track the card that says so is fitted too: it is the current track's card, and marks left from the end
    // of the last track would otherwise keep its rows hidden.
    if(noTrackRow&&!noTrackRow.hidden) shownCards.push([noTrackRow,noTrackHeight]);
    // Measure every card first, then mark: marking only hides, so it moves nothing that was measured.
    shownCards.map(([row,height])=>[cardRowEnds(row),height]).forEach(([ends,height])=>fitCardRows(ends,height));
  }
  // #469 (the owner, 2026-12-31): a bar shows the chance that the listener keeps the track (keep_chance, fitted by the
  // worker on their own plays). The chart is a bar chart against 0 whose height never changes (the owner, 2027-01-01,
  // #483), and its top is the record: the highest chance any track has shown on screen in this listening session
  // (the owner, 2027-01-01, #501), so bars compare with the session's best track, not only with each other. A pause of
  // STAKE_SESSION_GAP_MS without playback ends the session, as in the worker (retention.SOUND_GAP_S). A track without
  // a chance (an older worker, too few plays) brings back the bet for the whole chart, with a record of its own.
  // The record lives in localStorage (where the page has it), so a new page version, a reload or a worker restart in
  // the middle of listening keeps it; view.stakeRecord holds it while the page runs.
  const STAKE_SESSION_GAP_MS=30*60*1000, STAKE_RECORD_STORE='adhd.stakeRecord', STAKE_RECORD_SAVE_MS=60*1000;
  function loadStakeRecord(){
    try{
      const s=JSON.parse(globalThis.localStorage?.getItem(STAKE_RECORD_STORE)||'null');
      const value=v=>Number.isFinite(v)?Math.max(0,Math.min(100,v)):null;
      // A time ahead of the clock (the clock was set back) is no session to carry on.
      return s&&typeof s==='object'&&Number.isFinite(s.at)&&s.at<=Date.now()?{keep:value(s.keep),bet:value(s.bet),at:s.at,track:null,played:null,saved:s.at}:null;
    }catch(e){ return null }
  }
  function saveStakeRecord(kept){
    try{ globalThis.localStorage?.setItem(STAKE_RECORD_STORE,JSON.stringify({keep:kept.keep,bet:kept.bet,at:kept.at})); kept.saved=kept.at }catch(e){}
  }
  // kind null only keeps the session alive (the list layout draws no chart).
  function stakeRecord(kind,stakes,current,played){
    const now=Date.now();
    if(!view.stakeRecord) view.stakeRecord=loadStakeRecord();
    let kept=view.stakeRecord, changed=false;
    if(!kept||now-kept.at>STAKE_SESSION_GAP_MS||now<kept.at){ kept=view.stakeRecord={keep:null,bet:null,at:now,track:null,played:null,saved:null}; changed=true }
    // The session goes on while a track plays: the clock moves or another track is current. A paused page does not
    // keep the record alive.
    const playing=Boolean(current&&(kept.track!==current||kept.played!==played));
    if(playing){ kept.at=now; kept.track=current; kept.played=played }
    if(kind) for(const stake of stakes) if(kept[kind]===null||stake>kept[kind]){ kept[kind]=stake; changed=true }
    // Only a window that plays writes, so an idle second window never overwrites the playing one's record; the store
    // is written when the record changes and at most once a minute otherwise.
    if(playing&&(kept.keep!==null||kept.bet!==null)&&(changed||kept.saved===null||kept.at-kept.saved>=STAKE_RECORD_SAVE_MS)) saveStakeRecord(kept);
    return kind?kept[kind]:null;
  }
  const keepPercent=track=>Number.isFinite(track?.keep_chance)?Math.round(Math.max(0,Math.min(1,track.keep_chance))*100):null;
  const barText=track=>{const chance=keepPercent(track);return chance===null?stakeText(track.bet_score):chance+'%'};
  function drawStakeAxis(left,right,baseline,low,high,percent){
    const digits=high>low?Math.max(1,Math.min(5,Math.ceil(-Math.log10(high-low)))):1;
    for(const [line,id,y,value] of [['bet-high','bet-max',0,high],['bet-low','bet-min',baseline,low===high?null:low]]){
      const label=$(id), grid=$(line);
      label.textContent=value===null?'':String(Number(value.toFixed(digits)))+(percent&&value?'%':'');
      label.setAttribute('x',2);label.setAttribute('y',y===0?12:y-3);
      for(const [key,coordinate] of Object.entries({x1:left,x2:right,y1:y,y2:y})) grid.setAttribute(key,coordinate);
    }
  }
  function updateChartProgress(){
    if(!view.chartTimeline){
      const track=host.cur();
      if(track) stakeRecord(null,[],'q:'+String(queueKey(track)),host.X()?.pos()||0);
      return;
    }
    const {left,right,baseline,scale,items}=view.chartTimeline;
    if(items[0]?.phase==='current'&&(!host.cur()||items[0].key!=='q:'+String(queueKey(host.cur())))) return;
    const played=chartPosition(items[0]);
    const finished=items[0]?.phase==='current'&&played>=items[0].seconds;
    const current=items[0]?.phase==='current'?items[0]:null;
    // M46: zoom stretches the time axis; the far end of the queue is clipped at the left edge.
    const zoom=view.chartTimeline.zoom||1, zoomed=scale*zoom;
    // The owner 2026-12-08: a resize never stretches or squeezes the timeline; tracks that do not fit are hidden at the
    // left edge. Only a current track longer than the whole width scales down (renderChart picks that scale).
    const currentWidth=current?Math.min(right-left,(current.seconds-played)*zoomed):0;
    view.chartTimeline.queuedScale=scale;
    // Single-next (one track waits): it takes the room the current track frees, as before.
    const waitingSeconds=items.slice(current?1:0).reduce((sum,item)=>sum+item.seconds,0);
    const queuedScale=view.chartTimeline.single&&waitingSeconds?(right-left-currentWidth)/waitingSeconds:zoomed;
    // Where each bar lands, first with arithmetic only: only a bar on screen can set the session's record, so a track
    // off the left edge or the finished current track does not count (#483, #501).
    let edge=right;
    const spans=items.map(item=>{
      const width=item.phase==='current'?currentWidth:item.seconds*queuedScale;
      const start=edge-width, visibleLeft=Math.max(left,start), visibleRight=Math.min(right,edge);
      edge=start;
      return {visibleLeft,visibleRight,remaining:finished&&item.phase==='current'?0:Math.max(0,visibleRight-visibleLeft)};
    });
    const visible=items.filter((item,index)=>spans[index].remaining>0);
    const percent=visible.some(item=>item.keep!==null)&&visible.every(item=>item.keep!==null||item.bet===null);
    for(const item of items) item.stake=percent?item.keep:item.bet;
    const stakes=visible.map(item=>item.stake).filter(stake=>stake!==null);
    const record=stakeRecord(percent?'keep':'bet',stakes,current?.key,played);
    const high=stakes.length?record:null, low=high===null?null:0;
    drawStakeAxis(left,right,baseline,low,high,percent);
    let lastLabel=Infinity;
    items.forEach((item,index)=>{
      const {n,seconds,stake,phase}=item, {visibleLeft,visibleRight,remaining}=spans[index], x=visibleLeft+remaining/2;
      const label=percent?(item.keep===null?'—':item.keep+'%'):item.betText;
      if(n.value.textContent!==label) n.value.textContent=label;   // this runs on every progress tick
      n.segment.setAttribute('x',Math.min(right,visibleLeft).toFixed(3));
      n.segment.setAttribute('width',remaining.toFixed(3));
      n.g.setAttribute('visibility',remaining>0?'visible':'hidden');
      if(phase!=='current'&&n.row) n.row.hidden=remaining<=0;   // no chip below the chart for a track off the left edge
      const columnWidth=remaining-Math.min(4,remaining*.2);
      const py=stake===null||!remaining?baseline:low===high?0:Math.min(baseline-2,baseline*(high-stake)/(high-low));
      const remainingFraction=phase==='current'?1-played/seconds:1;
      const detailsVisible=positionTrackInfo(item,py,visibleRight,columnWidth,baseline,remainingFraction);
      n.bar.setAttribute('height',baseline-py);
      if(remaining<=0) return;
      n.bar.setAttribute('width',columnWidth.toFixed(3));
      n.bar.setAttribute('x',(remaining/2-columnWidth).toFixed(3));
      const labelX=Math.min(right-11,Math.max(left+11,x));
      const showLabel=!detailsVisible&&lastLabel-labelX>=24&&(phase!=='current'||columnWidth>=22);
      n.value.setAttribute('visibility',showLabel?'visible':'hidden');
      n.value.setAttribute('x',(labelX-x).toFixed(2));
      n.value.setAttribute('y',py<16?12:-7);
      if(showLabel) lastLabel=labelX;
      const position='translate('+x.toFixed(2)+'px,'+py.toFixed(2)+'px)';
      if(n.g.style.transform!==position) n.g.style.transform=position;
    });
  }
  function renderChart(){
    const list=$('track-list'), currentRow=$('track-current');
    // A page whose code was replaced in place draws nowhere (#372): a frame it asked for before the swap still runs,
    // and its $() answers every id with one stand-in node (only then are the list and the card one node), so any move
    // of nodes below, the cover's included, would put that node inside itself.
    if(list===currentRow) return;
    const entries=chartEntries(), root=$('bet-bars'), bands=$('bet-segments'), keep=new Set();
    if(list.children[0]!==currentRow) list.insertBefore(currentRow,list.children[0]||null);
    if(!host.cur()){
      view.cardPlace=null;   // the card that says no track is playing: the next track's card appears without a glide (#520)
      currentRow.dataset.key='';
      currentRow.dataset.alone=String(!entries.length);   // the card fills the chart only while no queued card is drawn (#385)
      currentRow.dataset.hide='';
      currentRow.dataset.compact='false';
      currentRow.hidden=false;
      currentRow.removeAttribute('data-platform');
      currentRow.style.borderLeftColor='';
      currentRow.style.width='';
      currentRow.style.top='';
      currentRow.style.height=NO_TRACK_CARD_PX+'px';
      orientCard(currentRow,null);
      $('track-current-stake').textContent='';
      $('track-current-reasons').textContent='';
      $('track-current-components').textContent='';
      showTrackArtwork($('track-current-artwork'),[],0,0);
      $('track-current-media').textContent='';
      $('track-current-origins').textContent='';
    }
    const bounds=$('queue-plot').getBoundingClientRect?.()||{}, width=Math.max(32,bounds.width||620);
    const chart=$('bet-chart'), height=chart.getBoundingClientRect?.().height||300;
    const left=25, right=width, baseline=height-14;
    const make=tag=>document.createElementNS('http://www.w3.org/2000/svg',tag);
    chart.setAttribute('viewBox','0 0 '+width+' '+height);
    const durations=entries.map(chartDuration), placeholder=durations.find(Boolean)??1;
    const usedColors=new Set(entries.map(t=>chartNodes.get(t.key)?.color).filter(Boolean));
    const items=entries.map((t,i)=>{
      keep.add(t.key); let n=chartNodes.get(t.key);
      if(!n){
        const g=make('g'), segment=make('rect'), bar=make('rect'), value=make('text'), title=make('title'), color=nextTrackColor(usedColors);
        g.setAttribute('class','bet-bar');bar.setAttribute('class','bet-column');bar.setAttribute('fill',color);
        value.setAttribute('class','bet-value');value.setAttribute('fill',color);
        segment.setAttribute('class','bet-segment');segment.setAttribute('height',6);
        segment.setAttribute('fill',color);segment.setAttribute('stroke',color);
        g.appendChild(bar);g.appendChild(value);g.appendChild(title);
        n={g,segment,bar,value,title,color};chartNodes.set(t.key,n);
        bands.appendChild(segment);
      }
      const chance=keepPercent(t), bet=stakePoints(t.bet_score), known=chance!==null||bet!==null;
      const theme=trackTheme(t.platform);
      n.artwork=trackArtwork(t);
      const full=[t.artists,t.title].filter(Boolean).join(' — '), origins=provenanceText(t);
      n.g.setAttribute('data-key',t.key);n.g.setAttribute('data-phase',t.phase);n.g.setAttribute('data-unknown',String(!known));
      n.segment.setAttribute('data-phase',t.phase);
      n.g.setAttribute('data-platform',theme);n.segment.setAttribute('data-platform',theme);
      n.segment.setAttribute('y',baseline+5);
      n.segment.setAttribute('data-duration',durations[i]==null?'unknown':'known');
      n.value.textContent=barText(t);   // updateChartProgress sets the scale the whole chart shares
      const audio='Звук: '+(t.audio_platform?platformName(t.audio_platform):'локальный файл')+(t.excerpt?' · отрывок':'');
      const catalog='Каталог: '+platformName(t.platform);
      const tooltip=full+(chance===null?'':' · Шанс дослушать '+chance+'%')+' · '+(bet!==null?'Ставка '+stakeText(t.bet_score):'Ставки ещё нет')+'\n'+audio+'\n'+catalog+'\n'+origins
        +(durations[i]==null?'\nДлительность неизвестна':'');
      if(n.title.textContent!==tooltip)n.title.textContent=tooltip;
      n.g.setAttribute('aria-label',n.title.textContent);
      renderTrackRow(t,n,durations[i],audio,i+(host.cur()?0:1));
      if(root.children[i]!==n.g)root.insertBefore(n.g,root.children[i]||null);
      return {n,key:t.key,phase:t.phase,seconds:durations[i]??placeholder,keep:chance,bet,betText:stakeText(t.bet_score),
              stake:chance??bet};
    });
    for(const [key,n]of chartNodes){if(!keep.has(key)){n.g.remove();n.segment.remove();n.row?.remove();chartNodes.delete(key)}}
    if(host.listLayout()){ layoutList(items); view.chartTimeline=null; return }
    delete $('player-shell').dataset.layout; view.listState=null; placeCurrentMedia(false);
    const total=items.reduce((sum,item)=>sum+item.seconds,0);
    const previous=view.chartTimeline?.items||[];
    // Fixed seconds-to-pixels, so resizing only shows or hides tracks; scaling starts when one track no longer fits.
    // One track on the timeline (single-next) fills the width: that is where scaling and adaptation start.
    const single=items.length===1||(host.selection()?.single_next&&items[0]?.phase==='current');
    const fitted=(right-left)/(items[0]?.seconds||1);
    const scale=single?fitted:Math.min(TIMELINE_PX_PER_SECOND,fitted);
    const queued=items.filter(item=>item.phase!=='current').length;
    const zoomable=queued>1;   // M46: only once more than one track waits
    $('timeline-zoom').hidden=!zoomable;
    $('zoom-level').textContent=(zoomable?view.timelineZoom:1)+'×';
    $('zoom-out').disabled=!zoomable||view.timelineZoom<=ZOOM_STEPS[0];
    $('zoom-in').disabled=!zoomable||view.timelineZoom>=ZOOM_STEPS.at(-1);
    view.chartTimeline={left,right,baseline,scale,items,single,zoom:zoomable?view.timelineZoom:1};
    updateChartProgress();
  }
  const ZOOM_STEPS=[1,1.5,2,3,4,6,8];
  function zoomTimeline(direction){
    const index=ZOOM_STEPS.indexOf(view.timelineZoom)+direction;
    const next=ZOOM_STEPS[Math.max(0,Math.min(ZOOM_STEPS.length-1,index))];
    if(next===view.timelineZoom||$('timeline-zoom').hidden) return;
    view.timelineZoom=next; fit();
  }
  $('zoom-in').onclick=()=>zoomTimeline(1);
  $('zoom-out').onclick=()=>zoomTimeline(-1);
  $('zoom-level').ondblclick=()=>{ view.timelineZoom=1; fit() };
  $('queue-plot').onwheel=event=>{
    if(!event.ctrlKey||$('timeline-zoom').hidden) return;
    event.preventDefault(); zoomTimeline(event.deltaY<0?1:-1);
  };
  // Before a new version takes over: drop the nodes this version built, so the next one builds its own.
  function dispose(){
    for(const [key,n] of chartNodes){ n.g.remove(); n.segment.remove(); n.row?.remove(); chartNodes.delete(key) }
    view.chartTimeline=null; view.listState=null;
  }
  return {renderChart, updateChartProgress, updateListProgress, zoomTimeline, listLayout, listCurrentHeight, orientCard, showTrackArtwork, sharperArtwork, trackArtwork, trackCardShape, dispose,
    remounted(){ fit() }};   // draw the queue again with the new code
}
