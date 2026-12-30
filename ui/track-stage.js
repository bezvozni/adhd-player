// UI block: the stage of the current track's card. The owner 2026-12-29: the background of the track block depends on
// the track, not one look per platform. Behind the card's text it shows a large, blurred and darkened copy of the
// track's own cover, tinted with a colour taken from that cover. A track without a cover, or whose cover cannot be
// read, gets a colour drawn from its artist and title, so the same track always looks the same and two tracks from one
// platform look different. See ui/README.md for what a block is.
//
// host.cur() is the track on show (null when none), host.artwork(track) its cover addresses (already checked by the
// queue view), host.reducedMotion() whether the listener asked for less motion.
// FADE_MS: how long a new cover fades in; 0 shows it at once. Every animation is agreed with the owner first
// (dev/SPEC.md 11.5), and this one is not yet, so it stays 0 until they say yes.
const FADE_MS=0;
export function mount(host, saved){
  const {$}=host;
  // Colours read from covers, kept across a new version of this file: key -> colour.
  const covers=new Map(Object.entries(saved?.covers&&typeof saved.covers==='object'?saved.covers:{}));
  let shown=null;   // {key, url, color, source, cover: loading|shown|failed|none} of the track the stage shows now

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
  function trackKey(track){ return String(track?.videoId??track?.queue_id??'') }
  function colorFor(track){ return covers.get(trackKey(track))??nameColor(track) }
  function setAccent(color){
    const row=$('track-current');
    if(row.style.setProperty) row.style.setProperty('--track-accent',color); else row.style['--track-accent']=color;
  }
  // Read the cover's pixels. Only a cover served with CORS can be read; otherwise the name's colour stays.
  function readCover(image){
    try{
      const canvas=document.createElement('canvas'), size=24;
      canvas.width=size; canvas.height=size;
      const context=canvas.getContext?.('2d',{willReadFrequently:true});
      if(!context) return null;
      context.drawImage(image,0,0,size,size);
      return coverColor(context.getImageData(0,0,size,size).data);
    }catch{ return null }
  }
  function showImage(image){
    const ambient=$('track-ambient');
    for(const old of [...ambient.children]) if(old!==image) old.remove();
    if(image.parentNode!==ambient) ambient.appendChild(image);
    if(FADE_MS&&!host.reducedMotion()) image.animate?.([{opacity:0},{opacity:.9}],{duration:FADE_MS,easing:'ease-out'});
  }
  // First with CORS, so the colour can be read; a cover host without CORS refuses that, then the picture alone.
  function loadCover(key,url,cors){
    const image=document.createElement('img');
    image.className='track-ambient-image';
    image.setAttribute('alt',''); image.setAttribute('decoding','async'); image.setAttribute('referrerpolicy','no-referrer');
    if(cors) image.crossOrigin='anonymous';
    image.onload=()=>{
      if(shown?.key!==key) return;
      showImage(image); shown.cover='shown';
      const color=cors?readCover(image):null;
      if(color){
        covers.delete(key); covers.set(key,color);
        while(covers.size>300) covers.delete(covers.keys().next().value);   // the oldest go first
        shown.color=color; shown.source='cover'; setAccent(color);
      }
      mark();
    };
    image.onerror=()=>{
      if(shown?.key!==key) return;
      if(cors) return loadCover(key,url,false);
      for(const old of [...$('track-ambient').children]) old.remove();
      shown.cover='failed'; mark();   // not asked again until the track or its cover changes
    };
    image.setAttribute('src',url);
  }
  function mark(){
    const ambient=$('track-ambient');
    ambient.dataset.source=shown?.source??'';
    ambient.dataset.cover=shown?.cover??'none';
  }
  function render(){
    const track=host.cur(), row=$('track-current'), ambient=$('track-ambient');
    if(!track){
      if(shown){ shown=null; for(const old of [...ambient.children]) old.remove(); delete row.dataset.ambient; mark() }
      return;
    }
    const key=trackKey(track), url=(host.artwork(track)||[])[0]||null;
    if(shown?.key===key&&shown.url===url) return;
    const known=covers.get(key);
    shown={key,url,color:known??nameColor(track),source:known?'cover':'name',cover:url?'loading':'none'};
    row.dataset.ambient='';
    setAccent(shown.color);
    if(url) loadCover(key,url,true);
    else for(const old of [...ambient.children]) old.remove();
    mark();
  }
  function dispose(){
    for(const old of [...$('track-ambient').children]) old.remove();
    shown=null;
  }
  return {render, dispose, remounted(){ render() }, state:()=>({covers:Object.fromEntries(covers)}),
    colorFor, nameColor, coverColor, shownColor:()=>shown?.color??null};
}
