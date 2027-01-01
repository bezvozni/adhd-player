// UI block: the stage of the current track's card. The owner 2026-12-29: the background of the track block depends on
// the track, not one look per platform. Behind the card's text it shows a large, blurred and darkened copy of the
// track's own cover, tinted with a colour taken from that cover. A track without a cover, or whose cover cannot be
// read, gets a colour drawn from its artist and title, so the same track always looks the same and two tracks from one
// platform look different. See ui/README.md for what a block is.
//
// host.cur() is the track on show (null when none), host.artwork(track) its cover addresses (already checked by the
// queue view), host.reducedMotion() whether the listener asked for less motion. The page hands prepare(track) the next
// track twice a second, so its cover is ready when it comes (#504).
// FADE_MS: how long a new cover fades in. Every animation is agreed with the owner first (dev/SPEC.md 11.5); the
// owner agreed to this one on 2026-12-30.
const FADE_MS=700;
// COPY: the width of the cover's darkened copy, px. Stretched over the card, its pixels stay smaller than the blur
// in a window up to 4000 px wide.
const COPY=160;
// BLUR: how blurred the copy looks in the window, px. The blur, the saturation and the darkening are drawn into the copy
// once, when the cover arrives (#491): a CSS filter is applied again by the compositor on every frame the window draws,
// and the card's clock and videos make it draw all the time, which cost a fifth of the frames.
const BLUR=28;
// What the background does to a cover that cannot be read: as dark as a white one needs.
const UNREAD='saturate(1.8) brightness(.32)';
export function mount(host, saved){
  const {$}=host;
  // Colours read from covers, kept across a new version of this file: key -> colour.
  const covers=new Map(Object.entries(saved?.covers&&typeof saved.covers==='object'?saved.covers:{}));
  let shown=null;   // {key, urls, color, source, cover: loading|shown|failed|none} of the track the stage shows now
  // The brightest a cover may be behind the text, as a share of white: the card's grey text stays readable on it.
  const BRIGHTEST=.32;

  // The same text always gives the same colour (FNV-1a over the name, spread over the hue circle).
  function nameColor(track){
    const text=[track?.artists,track?.title].filter(Boolean).join(' — ').toLowerCase()||String(track?.videoId??'');
    let hash=2166136261;
    for(const char of text){ hash^=char.codePointAt(0); hash=Math.imul(hash,16777619)>>>0 }
    return 'hsl('+(hash%360)+' 52% 62%)';
  }
  // The colour of a cover: the hue that carries most colour (saturated, neither black nor white), brought to one
  // lightness so it reads on the dark card. A grey cover gives null: the name's colour is used instead.
  function coverColor(data){
    const bins=Array.from({length:12},()=>({weight:0,hue:0,sat:0}));
    let total=0;
    for(let i=0;i+3<data.length;i+=4){
      if(data[i+3]<128) continue;
      const r=data[i]/255, g=data[i+1]/255, b=data[i+2]/255, max=Math.max(r,g,b), min=Math.min(r,g,b);
      const chroma=max-min, light=(max+min)/2;
      if(chroma<.08) continue;
      const sat=chroma/(1-Math.abs(2*light-1)||1);
      let hue=max===r?((g-b)/chroma)%6:max===g?(b-r)/chroma+2:(r-g)/chroma+4;
      hue=(hue*60+360)%360;
      const weight=chroma*(1-Math.abs(2*light-1)*.6), bin=bins[Math.floor(hue/30)%12];
      bin.weight+=weight; bin.hue+=hue*weight; bin.sat+=sat*weight; total+=weight;
    }
    const best=bins.reduce((a,b)=>b.weight>a.weight?b:a);
    if(!best.weight||total<(data.length/4)*.02) return null;
    const hue=Math.round(best.hue/best.weight), sat=Math.round(Math.max(.45,Math.min(.75,best.sat/best.weight))*100);
    return 'hsl('+hue+' '+sat+'% 62%)';
  }
  // The cover's pixels made fit to stand behind the text: more saturated, and every one darkened by how bright it looks,
  // so that even a small white spot stays under BRIGHTEST while the dark parts keep their depth and colour.
  function darken(data){
    const out=new Uint8ClampedArray(data.length);
    for(let i=0;i+3<data.length;i+=4){
      const rgb=[data[i]/255,data[i+1]/255,data[i+2]/255], grey=.213*rgb[0]+.715*rgb[1]+.072*rgb[2];
      const strong=rgb.map(value=>Math.min(1,Math.max(0,grey+(value-grey)*1.8)));
      const [r,g,b]=strong.map(value=>value**2.2), level=(.213*r+.715*g+.072*b)**(1/2.2);
      const share=level?BRIGHTEST*(1-Math.exp(-level/BRIGHTEST))/level:1;
      strong.forEach((value,n)=>{ out[i+n]=Math.round(value*share*255) });
      out[i+3]=data[i+3];
    }
    return out;
  }
  function trackKey(track){ return String(track?.videoId??track?.queue_id??'') }
  function colorFor(track){ return covers.get(trackKey(track))??nameColor(track) }
  // The card and, in the docked playlist, the stage under the cards that holds its screens and cover (#382).
  function setAccent(color){
    for(const node of [$('track-current'),$('list-stage')]){
      if(!node) continue;
      if(node.style.setProperty) node.style.setProperty('--track-accent',color); else node.style['--track-accent']=color;
    }
  }
  const copyHeight=image=>Math.max(COPY/4,Math.min(COPY*2,Math.round(COPY*(image.naturalHeight/image.naturalWidth)||COPY)));
  // The blurred copy that the background shows: `source` drawn once with `filter` and the blur. The copy is stretched
  // over the window (110vw × 90vh, object-fit: cover), so its blur is BLUR divided by that stretch, for a window of at
  // least 400 × 600 (a hidden window reports none). Its outer pixels are repeated past its edges first, so the blur has
  // picture to take there and the edges stay as solid as the middle. null where a canvas has no filter: the caller
  // keeps a CSS one.
  function blurred(source,height,filter=''){
    try{
      const canvas=document.createElement('canvas'), context=(canvas.width=COPY,canvas.height=height,canvas.getContext?.('2d'));
      if(!context||!('filter' in context)) return null;
      const stretch=Math.max(1.1*Math.max(400,globalThis.innerWidth||0)/COPY,.9*Math.max(600,globalThis.innerHeight||0)/height);
      const blur=Math.max(1,BLUR/stretch), edge=Math.ceil(3*blur);
      const padded=document.createElement('canvas'), pad=(padded.width=COPY+2*edge,padded.height=height+2*edge,padded.getContext('2d'));
      pad.imageSmoothingQuality='high';
      pad.drawImage(source,edge,edge,COPY,height);
      pad.imageSmoothingEnabled=false;   // a row or column of pixels, repeated as it is
      pad.drawImage(padded,edge,edge,COPY,1,edge,0,COPY,edge);                                   // the top row, upward
      pad.drawImage(padded,edge,edge+height-1,COPY,1,edge,edge+height,COPY,edge);                // the bottom row, downward
      pad.drawImage(padded,edge,0,1,height+2*edge,0,0,edge,height+2*edge);                       // the left column, corners too
      pad.drawImage(padded,edge+COPY-1,0,1,height+2*edge,edge+COPY,0,edge,height+2*edge);        // the right column
      context.filter=(filter+' blur('+blur.toFixed(2)+'px)').trim();
      context.drawImage(padded,-edge,-edge);
      canvas.className='track-ambient-image';
      return canvas;
    }catch{ return null }
  }
  // Read the cover: its colour, and a small darkened copy to show instead of it (its pixels, stretched over the card, stay
  // smaller than the blur, so none can be seen). Only a cover served with CORS can be read.
  function readCover(image){
    try{
      const canvas=document.createElement('canvas'), width=COPY, height=copyHeight(image);
      canvas.width=width; canvas.height=height;
      const context=canvas.getContext?.('2d',{willReadFrequently:true});
      if(!context) return null;
      context.imageSmoothingQuality='high';
      context.drawImage(image,0,0,width,height);
      const pixels=context.getImageData(0,0,width,height), color=coverColor(pixels.data);
      pixels.data.set(darken(pixels.data)); context.putImageData(pixels,0,0);
      let picture=blurred(canvas,height);
      if(!picture){ picture=canvas; canvas.className='track-ambient-image'; canvas.style.filter='blur('+BLUR+'px)' }
      return {color,picture};
    }catch{ return null }
  }
  // A cover that cannot be read is still drawn into a blurred copy (a canvas may show a picture it may not read), as
  // dark as a white one needs; only without canvas filters is the picture itself shown, under a CSS filter.
  function unreadCover(image){
    const copy=blurred(image,copyHeight(image),UNREAD);
    if(copy) return copy;
    image.style.filter='blur('+BLUR+'px) '+UNREAD;
    return image;
  }
  const images=()=>[...$('track-ambient').children];
  // The new cover fades in over the old one, which goes only when it is fully covered: the card never drops to black.
  function showImage(image){
    const ambient=$('track-ambient');
    for(const old of images().slice(1,-1)) old.remove();   // a fast series of skips keeps the first, opaque one and the last
    ambient.appendChild(image);
    const below=()=>{ const all=images(); for(const old of all.slice(0,Math.max(0,all.indexOf(image)))) old.remove() };
    const fade=host.reducedMotion()?null:image.animate?.([{opacity:0},{opacity:.9}],{duration:FADE_MS,easing:'ease-out'});
    if(fade) fade.onfinish=below; else below();
  }
  function hideImages(){
    for(const old of images()){
      if(old.dataset.leaving==='') continue;
      old.dataset.leaving=''; delete old.dataset.urls;   // on its way out: an undone skip loads it again
      const fade=host.reducedMotion()?null:old.animate?.([{opacity:.9},{opacity:0}],{duration:FADE_MS,easing:'ease-out',fill:'forwards'});
      if(fade) fade.onfinish=()=>old.remove(); else old.remove();
    }
  }
  function takeColor(key,color){
    if(!color) return;
    covers.delete(key); covers.set(key,color);
    while(covers.size>300) covers.delete(covers.keys().next().value);   // the oldest go first
    shown.color=color; shown.source='cover';
  }
  // Each address first with CORS, so the colour can be read; a cover host without CORS refuses that, then the picture
  // alone; then the next address. done({picture, color}) with the picture ready to show, or done(null) when no address
  // gives one; nothing once wanted() says it is no longer needed.
  function fetchCover(urls,index,cors,wanted,done){
    const image=document.createElement('img');
    image.className='track-ambient-image';
    image.setAttribute('alt',''); image.setAttribute('decoding','async'); image.setAttribute('referrerpolicy','no-referrer');
    if(cors) image.crossOrigin='anonymous';
    image.onload=()=>{
      if(!wanted()) return;
      const read=cors?readCover(image):null, picture=read?.picture??unreadCover(image);
      picture.dataset.urls=urls.join(' '); if(read?.color) picture.dataset.color=read.color;
      done({picture,color:read?.color??null});
    };
    image.onerror=()=>{
      if(!wanted()) return;
      if(cors) return fetchCover(urls,index,false,wanted,done);
      if(index+1<urls.length) return fetchCover(urls,index+1,true,wanted,done);
      done(null);
    };
    image.setAttribute('src',urls[index]);
  }
  // The colour changes together with the picture.
  function showCover(key,cover){
    if(cover){ showImage(cover.picture); shown.cover='shown'; takeColor(key,cover.color) }
    else{ hideImages(); shown.cover='failed' }   // not asked again until the track or its cover changes
    setAccent(shown.color); mark();
  }
  function loadCover(key,urls){
    const all=urls.join(' ');
    fetchCover(urls,0,true,()=>shown?.key===key&&shown.urls===all,cover=>showCover(key,cover));
  }
  // #504: the next track's cover is loaded and read while the track before it plays, so when it comes the background
  // changes at once, and reading a cover (a long frame) does not fall into the change. key -> {urls, cover, done, shownNow}.
  const ready=new Map();
  function prepare(track){
    const key=trackKey(track), list=track?host.artwork(track)||[]:[], urls=list.join(' ');
    if(!key||!list.length||shown?.key===key||shown?.urls===urls||ready.get(key)?.urls===urls) return;   // same album: on show already
    const entry={urls,cover:null,done:false,shownNow:null};   // shownNow(): its track came while it was loading (render)
    ready.set(key,entry);
    while(ready.size>3) ready.delete(ready.keys().next().value);
    fetchCover(list,0,true,()=>ready.get(key)===entry||!!entry.shownNow?.(),cover=>{
      entry.cover=cover; entry.done=true;
      if(entry.shownNow?.()) showCover(key,cover);
    });
  }
  function mark(){
    const ambient=$('track-ambient');
    ambient.dataset.source=shown?.source??'';
    ambient.dataset.cover=shown?.cover??'none';
  }
  function render(){
    const track=host.cur(), row=$('track-current');
    if(!track){
      if(shown){ shown=null; for(const old of images()) old.remove(); delete row.dataset.ambient; mark() }
      return;
    }
    const key=trackKey(track), list=host.artwork(track)||[], urls=list.join(' ');
    if(shown?.key===key&&shown.urls===urls) return;
    const known=covers.get(key);
    const top=images().at(-1);
    shown={key,urls,color:known??nameColor(track),source:known?'cover':'name',cover:list.length?'loading':'none'};
    row.dataset.ambient='';
    const early=ready.get(key);
    ready.delete(key);
    if(list.length&&top?.dataset.urls===urls){   // an undone skip, or the next track of the same album: it is on show
      shown.cover='shown'; takeColor(key,top.dataset.color);
    }
    else if(list.length&&early?.done&&early.urls===urls) return showCover(key,early.cover);   // prepared (#504)
    else if(list.length&&early?.urls===urls) early.shownNow=()=>shown?.key===key&&shown.urls===urls;   // still loading: shown when it comes
    else if(list.length) loadCover(key,list);
    else hideImages();
    if(shown.cover!=='loading'||!top) setAccent(shown.color);   // else the old cover keeps its own colour until then
    mark();
  }
  function dispose(){
    for(const old of images()) old.remove();
    shown=null; ready.clear();
  }
  return {render, prepare, dispose, remounted(){ render() }, state:()=>({covers:Object.fromEntries(covers)}),
    colorFor, nameColor, coverColor, darken, shownColor:()=>shown?.color??null};
}
