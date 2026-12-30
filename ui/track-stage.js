// UI block: the stage of the current track's card. The owner 2026-12-29: the background of the track block depends on
// the track, not one look per platform. Behind the card's text it shows a large, blurred and darkened copy of the
// track's own cover, tinted with a colour taken from that cover. A track without a cover, or whose cover cannot be
// read, gets a colour drawn from its artist and title, so the same track always looks the same and two tracks from one
// platform look different. See ui/README.md for what a block is.
//
// host.cur() is the track on show (null when none), host.artwork(track) its cover addresses (already checked by the
// queue view), host.reducedMotion() whether the listener asked for less motion.
// FADE_MS: how long a new cover fades in. Every animation is agreed with the owner first (dev/SPEC.md 11.5); the
// owner agreed to this one on 2026-12-30.
const FADE_MS=700;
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
  // How much to darken a cover, so that its bright parts (after the filter's saturate(1.8)) stay under BRIGHTEST. What
  // counts is how bright a colour looks: a strong blue or red stays as it is, white and yellow go down. A cover that
  // cannot be read is taken for white.
  function coverDim(data){
    const levels=[];
    for(let i=0;i+3<data.length;i+=4){
      const rgb=[data[i]/255,data[i+1]/255,data[i+2]/255], grey=.213*rgb[0]+.715*rgb[1]+.072*rgb[2];
      const [r,g,b]=rgb.map(value=>Math.min(1,Math.max(0,grey+(value-grey)*1.8))**2.2);
      levels.push((.213*r+.715*g+.072*b)**(1/2.2));
    }
    levels.sort((a,b)=>a-b);
    const bright=levels[Math.floor(levels.length*.95)]??1;
    return Math.min(1,Math.max(BRIGHTEST,BRIGHTEST/(bright||BRIGHTEST)));
  }
  function trackKey(track){ return String(track?.videoId??track?.queue_id??'') }
  function colorFor(track){ return covers.get(trackKey(track))??nameColor(track) }
  function setAccent(color){
    const row=$('track-current');
    if(row.style.setProperty) row.style.setProperty('--track-accent',color); else row.style['--track-accent']=color;
  }
  // Read the cover's pixels: {color, dim}. Only a cover served with CORS can be read; otherwise the name's colour stays.
  function readCover(image){
    try{
      const canvas=document.createElement('canvas'), size=24;
      canvas.width=size; canvas.height=size;
      const context=canvas.getContext?.('2d',{willReadFrequently:true});
      if(!context) return null;
      context.drawImage(image,0,0,size,size);
      const data=context.getImageData(0,0,size,size).data;
      return {color:coverColor(data),dim:coverDim(data)};
    }catch{ return null }
  }
  const images=()=>[...$('track-ambient').children];
  // The new cover fades in over the old one, which goes only when it is fully covered: the card never drops to black.
  function showImage(image){
    const ambient=$('track-ambient');
    for(const old of images().slice(0,-2)) old.remove();   // a fast series of skips keeps two below the new one
    ambient.appendChild(image);
    const below=()=>{ const all=images(); for(const old of all.slice(0,Math.max(0,all.indexOf(image)))) old.remove() };
    const fade=host.reducedMotion()?null:image.animate?.([{opacity:0},{opacity:.9}],{duration:FADE_MS,easing:'ease-out'});
    if(fade) fade.onfinish=below; else below();
  }
  function hideImages(){
    for(const old of images()){
      delete old.dataset.urls;   // on its way out: an undone skip loads it again
      const fade=host.reducedMotion()?null:old.animate?.([{opacity:.9},{opacity:0}],{duration:FADE_MS,easing:'ease-out',fill:'forwards'});
      if(fade) fade.onfinish=()=>old.remove(); else old.remove();
    }
  }
  // Each address first with CORS, so the colour can be read; a cover host without CORS refuses that, then the picture
  // alone; then the next address. The colour changes together with the picture.
  function loadCover(key,urls,index,cors){
    const all=urls.join(' '), url=urls[index], current=()=>shown?.key===key&&shown.urls===all;
    const image=document.createElement('img');
    image.className='track-ambient-image';
    image.setAttribute('alt',''); image.setAttribute('decoding','async'); image.setAttribute('referrerpolicy','no-referrer');
    if(cors) image.crossOrigin='anonymous';
    image.onload=()=>{
      if(!current()) return;
      const read=cors?readCover(image):null;
      image.style.filter='blur(28px) saturate(1.8) brightness('+(read?.dim??BRIGHTEST).toFixed(2)+')';
      image.dataset.urls=all;
      showImage(image); shown.cover='shown';
      if(read?.color){
        covers.delete(key); covers.set(key,read.color);
        while(covers.size>300) covers.delete(covers.keys().next().value);   // the oldest go first
        shown.color=read.color; shown.source='cover';
      }
      setAccent(shown.color); mark();
    };
    image.onerror=()=>{
      if(!current()) return;
      if(cors) return loadCover(key,urls,index,false);
      if(index+1<urls.length) return loadCover(key,urls,index+1,true);
      hideImages(); setAccent(shown.color);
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
    if(list.length&&top?.dataset.urls===urls) shown.cover='shown';   // an undone skip: its cover is still on show
    else if(list.length) loadCover(key,list,0,true);
    else hideImages();
    if(shown.cover!=='loading'||!top) setAccent(shown.color);   // else the old cover keeps its own colour until then
    mark();
  }
  function dispose(){
    for(const old of images()) old.remove();
    shown=null;
  }
  return {render, dispose, remounted(){ render() }, state:()=>({covers:Object.fromEntries(covers)}),
    colorFor, nameColor, coverColor, coverDim, shownColor:()=>shown?.color??null};
}
