/* Offline execution of recovered browser controls. No SDKs, audio or HTTP. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

// The tests run as one promise chain on fake timers. When a test awaits a promise that never settles, node runs out
// of work and would exit 0 without running the rest; a run that did not reach the last line fails instead (issue #154).
let finished = false;
process.on('exit', code => {
  if (finished || code !== 0) return;
  console.error('Browser contracts did not finish: a test awaited a promise that never settled, so the tests after it did not run');
  process.exitCode = 1;
});

const html = fs.readFileSync(path.join(__dirname, '..', '..', 'player.html'), 'utf8');
const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].at(-1)[1];
// UI blocks (ui/*.js) are ES modules the page imports; here each one is evaluated inside the page's own context.
const uiDir = path.join(__dirname, '..', '..', 'ui');
const blockSources = Object.fromEntries(fs.readdirSync(uiDir).filter(n=>n.endsWith('.js'))
  .map(n=>[n.slice(0,-3), fs.readFileSync(path.join(uiDir,n),'utf8')]));
function installBlocks(context){
  vm.runInContext('globalThis.playerBlocks={}', context);
  for (const [name,source] of Object.entries(blockSources)) {
    assert(!/^\s*import\s/m.test(source), 'A block imports nothing: '+name);
    // Strict, as the browser runs a module: a block that assigns a name it does not declare fails here too.
    vm.runInContext('playerBlocks['+JSON.stringify(name)+']=(function(){\'use strict\';'+source.replace(/^export /gm,'')+'\n;return {mount}})()', context);
  }
  return context;
}
const htmlEscape=s=>String(s).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
class Element {
  constructor(tag='div'){this.tag=tag;this.children=[];this.attrs={};this.style={};this.dataset={};this.hidden=false;this.value='';this._text='';this._html='';this.parentNode=null}
  set textContent(v){this._text=String(v??'');this._html='';this.children=[]}
  get textContent(){return this.children.length?this.children.map(n=>n.textContent).join(''):this._text}
  set innerHTML(v){this._html=String(v);this._text='';this.children=[]}
  get innerHTML(){return this.children.length?this.children.map(n=>n.outerHTML).join(''):this._html||htmlEscape(this._text)}
  get outerHTML(){return '<'+this.tag+Object.entries({...this.attrs,...(this.className?{class:this.className}:{})}).map(([k,v])=>' '+k+'="'+htmlEscape(v)+'"').join('')+'>'+this.innerHTML+'</'+this.tag+'>'}
  setAttribute(k,v){this.attrs[k]=String(v)} getAttribute(k){return this.attrs[k]??null}
  removeAttribute(k){delete this.attrs[k]}
  appendChild(n){return this.insertBefore(n,null)}
  insertBefore(n,before){if(n===before)return n;
    for(let p=this;p;p=p.parentNode) if(p===n) throw new Error("HierarchyRequestError: Failed to execute 'insertBefore' on 'Node': The new child element contains the parent.");   // as a browser does
    n.remove();const i=before?this.children.indexOf(before):-1;this.children.splice(i<0?this.children.length:i,0,n);n.parentNode=this;return n}
  remove(){if(this.parentNode){const a=this.parentNode.children;a.splice(a.indexOf(this),1);this.parentNode=null}}
}
const elements = new Map();
const element = id => {
  if (!elements.has(id)) elements.set(id,new Element());
  return elements.get(id);
};
let clock=0, timerId=0;
const timers=new Map();
function advance(ms){
  const until=clock+ms;
  while(true){
    const due=[...timers].filter(([,t])=>t.at<=until).sort((a,b)=>a[1].at-b[1].at)[0];
    if(!due) break;
    clock=due[1].at; timers.delete(due[0]); due[1].fn();
  }
  clock=until;
}
const context = vm.createContext({
  console, URL,
  location:{search:'?preview&dev'},
  navigator:{sendBeacon(){}},
  document:{getElementById:element, querySelectorAll:()=>[], addEventListener(){},
    createElement:tag=>new Element(tag),createElementNS:(ns,tag)=>new Element(tag),
    visibilityState:'visible', hasFocus:()=>true,
    documentElement:{clientWidth:1200,clientHeight:900,scrollWidth:1200,scrollHeight:900}},
  addEventListener(){}, setInterval(){}, requestAnimationFrame:fn=>fn(),
  setTimeout(fn,ms){ const id=++timerId; timers.set(id,{at:clock+ms,fn}); return id },
  clearTimeout(id){ timers.delete(id) },
  performance:{now:()=>0},
  innerWidth:1200, innerHeight:900,
});
context.window = context;
installBlocks(context);
// Suppress only initial page activation; exercise the original control functions.
vm.runInContext(script.replace(/\napplyMode\(\);\s*$/, '\n'), context, {timeout:1000});
vm.runInContext(`
  var calls=[], seeks=[], moves=[], played=0, savedRefill=refill, savedPlay=play, savedShowQueue=showQueue;
  api=async (url,body)=>{ calls.push({url,body}); return [] };
  refill=async ()=>{};
  cur={queue_id:'fixture-queue',videoId:'sp:fixture',title:'Momentum',artists:'Fixture Artist',platform:'spotify'};
  X={pos:()=>20,dur:()=>100,seek:p=>seeks.push(p),play:()=>played++,pause(){}};
  started=true; started_=true; dwell=3; halfskip=false;
  var originalNext=nextTrack;
  nextTrack=kind=>moves.push(kind);
`, context);

vm.runInContext("calls=[]; halfskip=true; ev('early')", context);
assert.equal(vm.runInContext('calls[0].body.dwell', context), 3);
assert.equal(vm.runInContext('calls[0].body.pos', context), 20);
assert.equal(vm.runInContext('calls[0].body.halfskip', context), true);
assert.equal(vm.runInContext('calls[0].body.queue_id',context),'fixture-queue');
assert.equal(vm.runInContext('calls[0].body.queue_size',context),0);
assert.equal(vm.runInContext('calls[0].body.manual_switch',context),false);

vm.runInContext('calls=[]; like()', context);
assert.equal(vm.runInContext("calls.find(x=>x.url==='/api/rate').body.rating", context), 'LIKE');
vm.runInContext('started=false; calls=[]; like()', context);
assert.equal(vm.runInContext('played', context), 1);
assert.equal(vm.runInContext('calls.length', context), 0);

vm.runInContext(`
  started=true; nextTrack=originalNext; play=async ()=>{played++};
  q=[{queue_id:'queued-1',videoId:'sp:queued'},{queue_id:'queued-2',videoId:'sp:second'}];
  nextTrack('end');
`, context);
assert.equal(vm.runInContext('JSON.stringify(q.map(queueKey))',context),JSON.stringify(['queued-1','queued-2']));
assert.equal(vm.runInContext('played',context),2);
assert(!html.includes('src="https://www.youtube.com/iframe_api"'));
assert(html.includes("addEventListener('DOMContentLoaded', startUp, {once:true})"));
const created=[];
context.Audio=class {
  constructor(){ this.currentTime=0; this.duration=100; this.listeners={}; created.push(this) }
  addEventListener(kind, fn){ this.listeners[kind]=fn }
  load(){}
  pause(){ this.paused=true }
  play(){ this.paused=false; return Promise.resolve() }
  removeAttribute(name){ delete this[name] }
};
vm.runInContext(`
  var first={videoId:'sc:first',audio_url:'/api/audio?v=sc:first'};
  var second={videoId:'sc:second',audio_url:'/api/audio?v=sc:second'};
  cur=first; q=[second]; X=B.local;
  B.local.prime([first,second]);
  var prepared=B.local.files.get(second.videoId);
  cur=second; B.local.load(second); B.local.seek(60);
`, context);
assert.equal(created.length,2);
assert.equal(vm.runInContext('B.local.audio===prepared',context),true);
assert.equal(vm.runInContext('B.local.pos()',context),60);
assert.equal(created[1].paused,false);
assert(!html.includes('src="https://sdk.scdn.co/spotify-player.js"'));
assert(!html.includes('src="https://w.soundcloud.com/player/api.js"'));

// prev: the state an older generation handed over (LIVE.handover()). The page code then runs as the newer generation
// of an in-place update: it takes that state over at its end, as after the #live-host script's swap.
// globals: more names for the page's context, there before the page code runs (volumeHarness: fetch, localStorage).
function gestureHarness(query='',prev=null,globals={}){
  let now=0, id=0;
  const pending=new Map(), dom=new Map(), handlers=new Map(), beacons=[], frames=[];
  const getElement=key=>{
    if(!dom.has(key)) dom.set(key,new Element());
    return dom.get(key);
  };
  const c=vm.createContext({console,URL,performance:{now:()=>now},location:{search:query},navigator:{sendBeacon(url,body){ beacons.push({url,body:JSON.parse(body)}) }},
    document:{getElementById:getElement,querySelectorAll:()=>[],addEventListener(){},
      createElement:tag=>new Element(tag),createElementNS:(ns,tag)=>new Element(tag),
      visibilityState:'visible',hasFocus:()=>true,
      documentElement:{clientWidth:1200,clientHeight:900,scrollWidth:1200,scrollHeight:900}},
    addEventListener(name,fn){handlers.set(name,fn)},setInterval(){},requestAnimationFrame:fn=>frames.push(fn),
    setTimeout(fn,ms){ const key=++id; pending.set(key,{at:now+ms,fn}); return key },
    clearTimeout(key){ pending.delete(key) },
    Audio:class {
      constructor(){ this.currentTime=0; this.duration=100; this.listeners={}; this.paused=true }
      get ended(){ return this.currentTime>=this.duration }
      addEventListener(kind,fn){ this.listeners[kind]=fn }
      load(){}
      pause(){ this.paused=true }
      play(){ this.paused=false; this.listeners.playing?.(); return Promise.resolve() }
      removeAttribute(name){ delete this[name] }
    },
    ...globals,
  });
  c.window=c;
  if(prev) c.playerLive={enter:()=>({alive:()=>true,prev})};
  installBlocks(c);
  const run=code=>vm.runInContext(code,c);
  run(script.replace(/\napplyMode\(\);\s*$/, '\n'));
  run(`
    var calls=[];
    var savedApi=api;
    api=async (url,body)=>{ calls.push({url,body}); return [] };
    // The volume requests are answered apart (volumeApi), so a test's own api() sees only the other requests. The
    // state poll waits forever here; volumeHarness() answers it.
    var volumeCalls=[];
    volumeApi=(url,body)=>{ volumeCalls.push({url,body}); return url.startsWith('/api/volume/state')?new Promise(()=>{}):Promise.resolve({ok:true}) };
    var savedRefresh=refreshDev, savedQueueView=showQueue;
    showQueue=()=>{}; refreshDev=async()=>{};
    var tracks=['a','b','c','d'].map(id=>({queue_id:'q-'+id,videoId:id,title:'Song '+id,artists:'Artist',audio_url:'/audio/'+id}));
    q=[...tracks];
  `);
  return {run,dom,
    flushFrames(){while(frames.length)frames.shift()()},
    fire(name){ handlers.get(name)?.() },
    beacons(){ return beacons.filter(x=>x.url==='/api/event').map(x=>x.body) },
    beaconUrls(){ return beacons.map(x=>x.url) },
    byes(){ return beacons.filter(x=>x.url==='/api/bye').map(x=>x.body) },
    async start(){
      await run('play()'); await settle(); this.tick(3000);
      run('X.audio.currentTime=3; X.audio.listeners.timeupdate(); X.seek(20); dwell=3; maxPos=20; lastPos=20; calls=[]');
    },
    tick(ms){
      const until=now+ms;
      while(true){
        const due=[...pending].filter(([,t])=>t.at<=until).sort((a,b)=>a[1].at-b[1].at)[0];
        if(!due) break;
        now=due[1].at; pending.delete(due[0]); due[1].fn();
      }
      now=until;
    },
    events(){ return JSON.parse(run("JSON.stringify(calls.filter(x=>x.url==='/api/event').map(x=>x.body))")) },
  };
}
async function settle(){ for(let i=0;i<12;i++) await Promise.resolve() }
// The page code is replaced in place (#live-host): the next generation gets LIVE.handover() and fresh markup.
// Issue #79: it shows what the old page showed, the playing mark while a track is heard and the pause with its button.
async function testReplacedPageKeepsWhatTheWindowShowed(){
  const replace=page=>page.run(`
    var handed=LIVE.handover();
    poll=async()=>{};   // the command poll startClocks() starts would spin on the stub api() that answers at once
    for(const id of ['player-shell','status','startbtn']) document.getElementById(id).dataset={};
    $('status').textContent=''; $('startbtn').textContent='Включить музыку'; $('startbtn').hidden=true;
    liveAdopt(handed);
  `);
  const shown=page=>JSON.parse(page.run(`JSON.stringify({playing:$('player-shell').dataset.playing??null,
    status:$('status').textContent, button:$('startbtn').hidden?null:$('startbtn').textContent})`));

  const playing=gestureHarness(); await playing.start();
  assert.equal(shown(playing).playing,'true');
  replace(playing);
  assert.deepEqual(shown(playing),{playing:'true',status:'',button:null},'A track that is heard stays marked as playing');

  const paused=gestureHarness(); await paused.start();
  paused.run('togglePause()');
  assert.deepEqual(shown(paused),{playing:'false',status:'Экстренная пауза · Можно продолжить',button:'Продолжить музыку'});
  replace(paused);
  assert.deepEqual(shown(paused),{playing:'false',status:'Экстренная пауза · Можно продолжить',button:'Продолжить музыку'},
    'A pause keeps its status and its button');
  await paused.run('resumePlayback()'); await settle();
  assert.deepEqual(shown(paused),{playing:'true',status:'',button:null},'The button of the new page resumes the track');

  // A track that is chosen and whose audio has not come yet: the window says so before and after. (After a track
  // ends: after a skip the track left would play on, issue #100.)
  const loading=gestureHarness(); await loading.start();
  loading.run("Audio.prototype.play=function(){ this.paused=false; return Promise.resolve() }");   // no 'playing' event
  await loading.run("nextTrack('end')"); await settle(); loading.tick(2000);
  assert.deepEqual(shown(loading),{playing:'false',status:'Жду звук…',button:null});
  replace(loading);
  assert.deepEqual(shown(loading),{playing:'false',status:'Жду звук…',button:null},'The status line says why it is silent');
  loading.run("X.audio.listeners.playing()");
  assert.deepEqual(shown(loading),{playing:'true',status:'',button:null},'and clears when the audio comes');
}
// Issue #92: a page replaced while the old page waited for the worker to name a track (the first one, "Нет готового трека",
// after a track ended, after a skip) starts the music by itself once a track is ready. The old page's requests and
// retry stop with the old code (issue #93). This decides from the handed-over state only; tests/visual/swap.spec.mjs
// runs the same cases with the real host script, two generations of the code and late answers.
async function testReplacedPageStartsMusicWhenNothingPlays(){
  const waiting=`api=(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/next')?new Promise(()=>{}):Promise.resolve([]) };`;
  const answering=`api=async(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/next')?tracks.map(t=>({...t})):[] };`;
  // older: the old page is from before #92 and hands over neither trackWait nor retrying.
  async function replace(page,{older=false,worker=answering}={}){
    page.run(`
      var handed=LIVE.handover(), versionBefore=playVersion;
      ${older?'delete handed.trackWait; delete handed.retrying; delete handed.yielding;':''}
      stopRetry(); clearTimeout(gate);          // the old generation's timers die with it
      poll=async()=>{};                         // the command poll would spin on the stub api() that answers at once
      refillPending=null; eventDelivery=null;   // the new generation has none of the old one's requests
      ${worker}
      liveAdopt(handed);
    `);
    for(let i=0;i<4;i++) await settle();
  }
  const now=page=>JSON.parse(page.run(`JSON.stringify({track:cur?.videoId??null, heard:!!(X?.audio&&!X.audio.paused&&!X.audio.ended),
    playing:$('player-shell').dataset.playing??null, asked:playVersion>versionBefore})`));

  const first=gestureHarness();
  first.run('q=[];'+waiting); first.run('play()'); await settle();
  assert.equal(first.run('cur'),null,'The old page waits for its first track');
  await replace(first);
  assert.deepEqual(now(first),{track:'a',heard:true,playing:'true',asked:true},'Waiting for the first track: the new page starts it');

  const empty=gestureHarness();
  empty.run("q=[]; api=async(url,body)=>{ calls.push({url,body}); return [] }"); await empty.run('play()'); await settle();
  assert.equal(empty.dom.get('title').textContent,'Нет готового трека');
  await replace(empty);
  assert.deepEqual(now(empty),{track:'a',heard:true,playing:'true',asked:true},'"Нет готового трека": the new page asks again and plays');

  const between=gestureHarness(); await between.start();
  between.run('q=[];'+waiting+' X.audio.currentTime=X.audio.duration; ended()'); await settle();
  assert.equal(between.run('cur.videoId'),'a','The old page waits for the next track after "a" ended');
  await replace(between);
  assert.deepEqual(now(between),{track:'b',heard:true,playing:'true',asked:true},'Between two tracks: the new page plays the next one');
  assert.equal(between.run("calls.filter(c=>c.url.startsWith('/api/next')).length")>=2,true);

  // After a skip the track left plays on, and the page code waits with its update (issue #100). Once that track has run
  // out, the old page waits for the next one like after any track.
  const skipped=gestureHarness(); await skipped.start();
  skipped.run('q=[]; exploration=null;'+waiting); skipped.run("nextTrack('early')"); await settle();
  assert.equal(skipped.run('LIVE.handover()===null&&!X.audio.paused'),true,'After a skip the track left plays on, and no handover is given');
  // A browser fires 'pause' and then 'ended' when the track reaches its end.
  skipped.run('X.audio.currentTime=X.audio.duration; X.audio.paused=true; X.audio.listeners.pause(); X.audio.listeners.ended()');
  await settle(); await skipped.run('eventDelivery');
  assert.equal(skipped.run('!!trackWait&&X.audio.ended'),true,'When it has run out the old page waits');
  assert.deepEqual(skipped.events().map(e=>e.kind),['early'],'and its end is not reported: the skip was');
  await replace(skipped);
  assert.deepEqual(now(skipped),{track:'b',heard:true,playing:'true',asked:true},'After a skip: the new page plays the next track');

  // A track in progress, or a pause: nothing starts.
  const playing=gestureHarness(); await playing.start();
  await replace(playing);
  assert.deepEqual(now(playing),{track:'a',heard:true,playing:'true',asked:false},'A playing track is left alone');
  const paused=gestureHarness(); await paused.start(); paused.run('togglePause()');
  await replace(paused);
  assert.deepEqual(now(paused),{track:'a',heard:false,playing:'false',asked:false},'A pause stays a pause');
  // Another window took over while this one waited for its first track: it keeps waiting for the listener.
  const yielded=gestureHarness();
  yielded.run(`q=[]; api=(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/next')?new Promise(()=>{})
    :Promise.resolve(url==='/api/alive'?{active:'another'}:[]) };`);
  yielded.run('play()'); await settle(); await yielded.run('yieldToActivePage()'); await settle();
  await replace(yielded);
  assert.deepEqual(now(yielded),{track:null,heard:false,playing:'false',asked:false},'A window that gave way stays quiet');

  // While the newer page waits on: the wait on show, and no button, since the music comes by itself.
  const slow=gestureHarness(); await slow.start();
  slow.run('q=[]; exploration=null;'+waiting); slow.run("nextTrack('end')"); await settle(); slow.tick(2000);
  assert.equal(slow.dom.get('title').textContent,'Выбираю следующий трек…');
  await replace(slow,{worker:waiting});
  assert.deepEqual([slow.dom.get('title').textContent,slow.dom.get('status').textContent,slow.dom.get('startbtn').hidden],
    ['Выбираю следующий трек…','Жду трек…',true],'The newer page shows the wait it took over, with nothing to press');

  // Paused while it waited for the next track (issue #143): the newer page keeps the skipped track out of the window,
  // and Resume asks for the next one.
  const pausedWait=gestureHarness(); await pausedWait.start();
  pausedWait.run('q=[]; exploration=null;'+waiting); pausedWait.run("nextTrack('early')"); await settle(); pausedWait.tick(2000);
  pausedWait.run('emergencyPause()');
  await replace(pausedWait,{worker:waiting});
  assert.deepEqual([pausedWait.dom.get('title').textContent,pausedWait.dom.get('status').textContent,now(pausedWait).heard],
    ['Выбираю следующий трек…','Экстренная пауза · Можно продолжить',false],'The newer page shows no track during the pause');
  pausedWait.run('resumePlayback()'); await settle();
  assert.equal(pausedWait.run('X.audio.paused'),true,'Resume after the swap does not play the skipped track again');

  // The worker failed to answer: the old page shows it and tries again every second. The newer page does too.
  const failing=gestureHarness();
  failing.run(`q=[]; api=(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/next')?Promise.reject(new Error('HTTP 500')):Promise.resolve([]) };`);
  failing.run('play()'); await settle(); failing.tick(1600); await settle();
  assert.equal(failing.dom.get('status').textContent,'Не удалось загрузить очередь…');
  await replace(failing);
  assert.deepEqual(now(failing),{track:'a',heard:true,playing:'true',asked:true},'After a failed answer: the new page asks again and plays');

  // A page from before this change does not say whether it waited: no track in progress stands for it, but a
  // window that gave way stays quiet.
  const olderFirst=gestureHarness();
  olderFirst.run('q=[];'+waiting); olderFirst.run('play()'); await settle();
  await replace(olderFirst,{older:true});
  assert.deepEqual(now(olderFirst),{track:'a',heard:true,playing:'true',asked:true},'An older page waiting for its first track');
  const olderYielded=gestureHarness();
  olderYielded.run(`q=[]; api=(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/next')?new Promise(()=>{})
    :Promise.resolve(url==='/api/alive'?{active:'another'}:[]) };`);
  olderYielded.run('play()'); await settle(); await olderYielded.run('yieldToActivePage()'); await settle();
  await replace(olderYielded,{older:true});
  assert.deepEqual(now(olderYielded),{track:null,heard:false,playing:'false',asked:false},'An older page that gave way stays quiet');
}
// Issue #197: the diagnostics' limits (LIM) are a constant of the page code, so the newer page does not take them
// from the old one. A page from before still hands them over, here shrunk: the newer page takes over everything
// else and draws the diagnostics at its own limits.
async function testReplacedPageKeepsItsOwnDiagnosticsLimits(){
  const page=gestureHarness('?dev'); await page.start();
  page.run("W={modern_score:.5,modern_evidence:'e'.repeat(200),vocal_score:0,vocal_evidence:'',sources:[]}");
  assert.equal(page.run("'LIM' in LIVE.handover()"),false,'The handover carries no diagnostics limits');
  page.run(`
    var older=LIVE.handover(); older.LIM={queue:1,log:1,src:1,ev:4,notes:1,srcw:4,wide:0};
    poll=async()=>{};   // the command poll startClocks() starts would spin on the stub api() that answers at once
    liveAdopt(older); render();
  `);
  assert.deepEqual(JSON.parse(page.run("JSON.stringify({track:cur.videoId, heard:!X.audio.paused})")),{track:'a',heard:true},
    'An older handover with LIM is taken over');
  const why=page.dom.get('why').innerHTML;
  assert(why.includes('e'.repeat(170)+'…')&&!why.includes('e'.repeat(171)),'The diagnostics keep the page\'s own limit');
}
async function testSkipBeforeSoundReportsNavigationEvidence(){
  const page=gestureHarness();
  page.run('Audio.prototype.play=function(){ this.paused=false; return Promise.resolve() }');
  await page.run('play()'); await settle();
  assert.equal(page.run('started_'),false,'Selecting a prepared file is not evidence of audible playback');
  page.run('var announced=visibleQueue()[0]; altx()');
  assert.equal(page.run('cur===announced'),true,'The announced ready choice switches before any server reply');
  page.tick(210); await settle();
  const event=page.events().find(e=>e.kind==='early');
  assert.equal(event.videoId,'a');
  assert.equal(event.manual_switch,true);
  assert.equal(event.dwell,0);
  assert.deepEqual(event.played,[],'No media progress is sent as explicit empty coverage');
  assert.equal(page.events().some(e=>e.kind==='start'),false,'A deferred play cannot create a platform start');
}
async function testPlayedRangesBelongToOneOccurrence(){
  const page=gestureHarness();
  await page.run('play()'); await settle();
  page.tick(100000);
  page.run(`
    X.audio.currentTime=100; X.audio.listeners.timeupdate();
    var reusedAudio=X.audio;
    reusedAudio.played={length:1,start:()=>0,end:()=>100};
    q=[{...tracks[0],queue_id:'second-occurrence'},...tracks.slice(1)];
  `);
  await page.run('play()'); await settle();
  assert.equal(page.run('X.audio===reusedAudio'),true,'The complete ready file remains cached');
  assert.equal(page.run("eventData('early',true).dwell"),0,'A replay cannot inherit the previous occurrence\'s listening');
  assert.equal(page.run('JSON.stringify(X.played())'),'[]');
  page.tick(500); page.run('X.audio.currentTime=.5; X.audio.listeners.timeupdate()');
  assert.equal(page.run('JSON.stringify(X.played())'),'[[0,0.5]]');
  page.run('X.pause()'); page.tick(3000);
  assert.equal(page.run('JSON.stringify(X.played())'),'[[0,0.5]]','Paused time adds no coverage');
  page.run('X.play(); X.seek(90)'); page.tick(500);
  page.run('X.audio.currentTime=90.5; X.audio.listeners.timeupdate()');
  assert.equal(page.run('JSON.stringify(X.played())'),'[[0,0.5],[90,90.5]]','A seek cannot bridge unheard audio');
  page.run('X.audio.muted=true; X.audio.listeners.volumechange()'); page.tick(1000);
  page.run('X.audio.currentTime=91.5; X.audio.muted=false; X.audio.listeners.volumechange()');
  page.tick(500); page.run('X.audio.currentTime=92; X.audio.listeners.timeupdate()');
  assert.equal(page.run('JSON.stringify(X.played())'),'[[0,0.5],[90,90.5],[91.5,92]]','Muted playback adds no coverage');
  assert.equal(page.run('eventData("end").dwell'),1.5);
}
async function testEmergencyPause(){
  const page=gestureHarness(); await page.start();
  await page.run('eventDelivery');
  page.run('calls=[]; var pausedTrack=cur, pausedAudio=X.audio; emergencyPause(); emergencyPause()');
  assert.equal(page.run('X.audio.paused'),true,'Emergency Pause stops the current audio immediately');
  assert.equal(page.run('X.pos()'),20);
  page.run("X.play(); ended(); failed('late error'); nextTrack('end'); altx()");
  page.tick(7000); await settle();
  assert.equal(page.run('cur===pausedTrack && X.audio===pausedAudio'),true);
  assert.equal(page.run('X.audio.paused'),true,'Automatic starts, errors and repeated commands cannot undo the pause');
  assert.equal(page.events().length,0,'Pause does not create listening feedback');
  assert.equal(page.run('calls.some(x=>x.url==="/api/rate")'),false);
  assert.equal(page.dom.get('startbtn').hidden,false);
  assert.equal(page.dom.get('startbtn').textContent,'Продолжить музыку');
  page.fire('pagehide');
  assert.equal(page.beacons().length,0,'Closing an emergency-paused page is not a skip');
  page.run('pausedAudio.paused=false; pausedAudio.listeners.playing()');
  assert.equal(page.run('pausedAudio.paused'),true,'A late playing event must be silenced even after the generation changed');
  await page.run('resumePlayback()'); await settle(); await page.run('eventDelivery');
  assert.equal(page.run('X.audio.paused'),false);
  assert.equal(page.run('cur===pausedTrack && X.pos()===20'),true,'Explicit resume keeps the same track and position');
  assert.equal(page.events().length,0,'Resuming an existing occurrence is not another start or a like');
  page.run(`
    var mediaActions=new Map();
    MediaMetadata=class {constructor(value){Object.assign(this,value)}};
    navigator.mediaSession={setActionHandler:(name,fn)=>mediaActions.set(name,fn)};
    showTrack(); mediaActions.get('pause')(); mediaActions.get('pause')();
  `);
  assert.equal(page.run('X.audio.paused'),true,'Media Pause has the same one-way emergency semantics');
  page.run("mediaActions.get('play')()");
  assert.equal(page.run('X.audio.paused'),false,'Media Play explicitly resumes without a volume command');
  assert.equal(page.run('X.pos()'),20);
  page.run('calls=[]; togglePause()');
  assert.equal(page.run('X.audio.paused'),true,'The Emergency Pause key pauses');
  await page.run('togglePause()'); await settle();
  assert.equal(page.run('X.audio.paused'),false,'Pressing it again resumes');
  assert.equal(page.run('X.pos()'),20,'on the same track and position');
  assert.equal(page.run('calls.some(x=>x.url==="/api/rate")'),false,'Toggling pause never rates');

  const waiting=gestureHarness();
  waiting.run(`
    q=[]; cur=null;
    var releaseQueue;
    refill=()=>new Promise(resolve=>{ releaseQueue=()=>{q=[...tracks];resolve()} });
    var pendingPlay=play();
    emergencyPause(); releaseQueue();
  `);
  await waiting.run('pendingPlay');
  assert.equal(waiting.run('cur'),null,'An outstanding queue request cannot start audio after Emergency Pause');
  waiting.tick(7000); await settle();
  assert.equal(waiting.run('X'),null);
  await waiting.run('resumePlayback()');
  assert.equal(waiting.run('cur.videoId'),'a');
  assert.equal(waiting.run('X.audio.paused'),false);

  const preview=gestureHarness(); await preview.start();
  preview.run('applyMode(); renderSelectionLab()');
  assert.equal(preview.run("$('dev').hidden && $('selection-lab').hidden"),true,'Lab and diagnostics stay out of the player window without ?dev');
  preview.run('altx(); emergencyPause()');
  preview.tick(250); await settle();
  assert.equal(preview.run('X.audio.paused'),true,'The optimistic skip timer cannot undo Emergency Pause');
  assert.equal(preview.run('cur.videoId'),'b');

  const late=gestureHarness();
  late.run(`
    var settleStart, rejectStart;
    Audio=class extends Audio {
      play(){this.paused=false; return new Promise((resolve,reject)=>{settleStart=resolve;rejectStart=reject})}
    };
  `);
  await late.run('play()');
  late.run("emergencyPause(); rejectStart({name:'NotSupportedError'})");
  await settle(); late.tick(7000);
  assert.equal(late.run('cur.videoId'),'a');
  assert.equal(late.run('X.audio.paused'),true);
  assert.equal(late.events().length,0,'A rejected start cancelled by pause cannot become an unplayable skip');
}
// Issue #108: the worker learns from the page's poll for keys whether its music sounds, so an update the listener asked
// for that restarts the worker waits for the end of the track. A paused page, a finished track and a guest say nothing.
async function testPollSaysWhetherMusicSounds(){
  const page=gestureHarness(); await page.start();
  page.run(`
    var polls=[], answerPoll=null, recordCalls=api;
    api=(url,body)=>{
      if(!url.startsWith('/api/cmd?')) return recordCalls(url,body);
      polls.push(url); return new Promise(resolve=>{ answerPoll=resolve });
    };
    poll();
  `);
  // Each poll also carries the page's report (#599, testPageReportsPauseAndBuffer): compared apart.
  const pid=page.run('PID'), last=()=>page.run("polls.at(-1).replace(/&caps=.*$/,'')");
  assert.equal(last(),'/api/cmd?pid='+pid+'&playing=1&skim=shown','A page whose music sounds says so in its poll');
  page.run("answerPoll({cmd:'pause'})"); await settle();
  assert.equal(page.run('X.audio.paused'),true);
  assert.equal(last(),'/api/cmd?pid='+pid+'&skim=shown','Paused: the next poll says nothing');
  // A browser reports "playing" a moment after play(): the poll right after the resume must not wait for it.
  page.run("var playingEvent=X.audio.listeners.playing; X.audio.listeners.playing=undefined; answerPoll({cmd:'resume'})");
  await settle();
  assert.equal(page.run('X.audio.paused||started'),false);
  assert.equal(last(),'/api/cmd?pid='+pid+'&playing=1&skim=shown','Resumed: it says so again');
  page.run('X.audio.listeners.playing=playingEvent; playingEvent()');
  page.run('X.audio.currentTime=X.audio.duration; answerPoll({cmd:null})'); await settle();
  assert.equal(last(),'/api/cmd?pid='+pid+'&skim=shown','A track that has ended sounds no more');
  assert.equal(page.run('polls.length'),4);
  const guest=gestureHarness('?guest');
  assert.equal(guest.run('X={audio:{paused:false,ended:false}}; sounding()'),false,
    'A guest page never holds an update back: its track ends do not reach the worker');
}
// Issue #599 (rules U3 and U19 of the update module, #330): every poll reports the listener's own pause and how far the
// track has played, is left and is buffered ahead, so an exe swap or a reload waits for that pause. caps=1 marks a page
// that reports; a guest or preview page, whose playing=1 the worker cannot rely on, sends no report at all.
async function testPageReportsPauseAndBuffer(){
  const page=gestureHarness(); await page.start();
  page.run(`
    var polls=[], answerPoll=null, recordCalls=api;
    api=(url,body)=>{
      if(!url.startsWith('/api/cmd?')) return recordCalls(url,body);
      polls.push(url); return new Promise(resolve=>{ answerPoll=resolve });
    };
    X.audio.buffered={length:2,start:i=>[0,40][i],end:i=>[35.25,60][i]};
    poll();
  `);
  const report=()=>Object.fromEntries(new URL('http://x'+page.run('polls.at(-1)')).searchParams);
  const fields=({pid,playing,skim,...rest})=>rest;
  assert.deepEqual(fields(report()),{caps:'1',paused:'0',pos_s:'20',left_s:'80',ahead_s:'15.3'},
    'A playing page reports that it reports, no pause, its position, what is left and what is buffered ahead');
  page.run("answerPoll({cmd:'pause'})"); await settle();
  assert.equal(report().paused,'1','The listener paused: every poll says so');
  page.run("answerPoll({cmd:null})"); await settle();
  assert.equal(report().paused,'1','and keeps saying so');
  page.run("answerPoll({cmd:'resume'})"); await settle();
  assert.equal(report().paused,'0','Resumed');
  // A stall is no pause of the listener's: the music is silent, yet the report says no pause.
  page.run("X.audio.paused=true; X.audio.currentTime=50; answerPoll({cmd:null})"); await settle();
  assert.deepEqual(fields(report()),{caps:'1',paused:'0',pos_s:'50',left_s:'50',ahead_s:'10'},'A stall reports no pause');
  // A position outside every buffered range has nothing buffered ahead; an unknown length has nothing left to say.
  page.run("X.audio.currentTime=37; X.audio.duration=NaN; answerPoll({cmd:null})"); await settle();
  assert.deepEqual(fields(report()),{caps:'1',paused:'0',pos_s:'37'},'Only what the audio knows is reported');
  page.run("X=null; answerPoll({cmd:null})"); await settle();
  assert.deepEqual(fields(report()),{caps:'1',paused:'0'},'No audio: the pause is still reported');
  // The goodbye carries the last report.
  page.run("X=B.local; X.audio.duration=100; X.audio.currentTime=30; answerPoll({cmd:'pause'})"); await settle();
  page.fire('pagehide');
  assert.deepEqual(page.byes().at(-1),{pid:page.run('PID'),caps:1,paused:1,pos_s:30,left_s:70,ahead_s:5.3},
    'The goodbye carries the report, so the worker knows the page left in a pause');
  const guest=gestureHarness('?guest'), preview=gestureHarness('?preview');
  for(const [name,other] of [['guest',guest],['preview',preview]]){
    other.run("X={audio:{paused:false,ended:false,currentTime:3,duration:100}}; emergencyPaused=true");
    assert.equal(other.run('reportAsk()'),'','A '+name+' page sends no report: the worker must not count on its silence');
    assert.equal(other.run('reportFields()'),null);
  }
}
// Issue #599 (rule U19, #330): after an update the module made in the listener's pause, the player comes back paused.
// Only a page left in the listener's pause within two minutes asks, without holding the start back, and only an answer
// of start_paused: true pauses: an older worker, which never says so, or an answer that says false, leaves it playing.
async function testStartsPausedOnlyWhenTold(){
  const storage=()=>{ const m=new Map(); return {getItem:k=>m.has(k)?m.get(k):null,setItem:(k,v)=>m.set(k,String(v)),
    removeItem:k=>m.delete(k),map:m} };
  function open({leftAgo=null,answer={cmd:null,start_paused:true},query='',localStorage=storage()}={}){
    if(leftAgo!==null) localStorage.setItem('adhd-player.left-paused',(Date.now()-leftAgo*1000)+' earlier-page');
    const page=gestureHarness(query,null,{localStorage});
    page.run(`
      var asks=[], answerAsk=null, recordCalls=api, realPoll=poll;
      poll=async()=>{};   // the command poll startClocks() starts would spin on the stub api() that answers at once
      api=(url,body)=>{
        if(!url.startsWith('/api/cmd?')) return recordCalls(url,body);
        asks.push(url); return new Promise(resolve=>{ answerAsk=resolve });
      };
    `);
    return {page,localStorage,
      async startUp(){ page.run('startUp()'); await settle(); page.tick(100); await settle() },
      async answer(){ page.run('answerAsk('+JSON.stringify(answer)+')'); await settle() },
      state(){ return JSON.parse(page.run(`JSON.stringify({asks:asks.length,paused:emergencyPaused,
        heard:!!(X?.audio&&!X.audio.paused&&!X.audio.ended),status:$('status').textContent})`)) }};
  }
  const told=open({leftAgo:10}); await told.startUp();
  assert.equal(told.state().heard,true,'The track starts at once: the answer is not waited for');
  assert.match(told.page.run('asks[0]'),/^\/api\/cmd\?pid=[^&]+&start=1&skim=shown&caps=1&paused=0/);
  assert.equal(told.localStorage.map.size,1,'The mark stays for the page that wrote it: another window may be paused');
  await told.answer();
  assert.deepEqual(told.state(),{asks:1,paused:true,heard:false,status:'Пауза после обновления · Можно продолжить'},
    'Told to start paused: the listener finds it paused');
  await told.page.run('resumePlayback()'); await settle();
  assert.equal(told.state().heard,true,'and resumes it as any pause');

  for(const [why,answer] of [['the worker says false',{cmd:null,start_paused:false}],['an older worker says nothing',{cmd:null}],
    ['the answer is not exactly true',{cmd:null,start_paused:1}]]){
    const page=open({leftAgo:10,answer}); await page.startUp(); await page.answer();
    assert.deepEqual(page.state(),{asks:1,paused:false,heard:true,status:''},'It plays when '+why);
  }
  const late=open({leftAgo:10}); await late.startUp(); late.page.tick(3000); await settle();
  late.page.run('answerAsk({cmd:null,start_paused:true})'); await settle();
  assert.equal(late.state().paused,false,'An answer later than 3 s counts as none: the music plays on');

  // The page after a swap plays (told false, too late, or the ask failed): no later start asks again, so a dead page's
  // mark never pauses music that a later start finds playing.
  for(const [why,answer] of [['told false',{cmd:null,start_paused:false}],['told too late',{cmd:null,start_paused:true,late:true}]]){
    const shared=storage(); shared.setItem('adhd-player.left-paused',(Date.now()-5000)+' dead-page');
    const next=open({localStorage:shared,answer}); await next.startUp();
    if(answer.late) next.page.tick(3001);
    await next.answer();
    assert.equal(next.state().heard,true);
    assert.equal(shared.getItem('adhd-player.left-paused'),null,'Played after a swap ('+why+'): the mark is spent');
    const third=open({localStorage:shared}); await third.startUp();
    assert.equal(third.state().asks,0,'and a later start does not ask ('+why+')');
  }
  // The listener pauses before the answer comes: the page's own fresh mark is not spent.
  const pausedFirst=open({answer:{cmd:null,start_paused:false},leftAgo:5}); await pausedFirst.startUp();
  pausedFirst.page.run('emergencyPause()'); await pausedFirst.answer();
  assert.equal(pausedFirst.localStorage.getItem('adhd-player.left-paused').split(' ')[1],pausedFirst.page.run('PID'),
    'Paused before the answer: the mark is this page\'s and stays');
  const failed=storage(); failed.setItem('adhd-player.left-paused',(Date.now()-5000)+' dead-page');
  const failing=open({localStorage:failed}); await failing.startUp();
  failing.page.run("api=()=>Promise.reject(new Error('down'))");
  // the first ask still waits: a second one, refused, stands for an ask that failed
  failing.page.run("askStartPaused()"); await settle();
  assert.equal(failed.getItem('adhd-player.left-paused'),null,'The ask failed and the page plays: the mark is spent');
  // A page whose music sounds clears any mark; a generation swapped out touches none.
  const sounding=open(); await sounding.startUp();
  sounding.localStorage.setItem('adhd-player.left-paused',Date.now()+' dead-page');
  sounding.page.run('noteLeftPaused()');
  assert.equal(sounding.localStorage.getItem('adhd-player.left-paused'),null,'A sounding page clears a dead page\'s mark');
  sounding.localStorage.setItem('adhd-player.left-paused',Date.now()+' live-page');
  sounding.page.run('LIVE.alive=()=>false; noteLeftPaused()');
  assert.match(sounding.localStorage.getItem('adhd-player.left-paused'),/ live-page$/,'A swapped-out generation touches no mark');
  // A whole round: a page left in the listener's pause, and the next page on the same storage asks.
  const before=open(); await before.startUp();
  before.page.run('emergencyPause()'); before.page.fire('pagehide');
  const after=open({localStorage:before.localStorage}); await after.startUp();
  assert.equal(after.state().asks,1,'The page after one left in the listener\'s pause asks');
  const expired=open({leftAgo:120.5}); await expired.startUp();
  assert.equal(expired.localStorage.map.size,0,'An expired mark goes');
  for(const [why,options] of [['it was not left in a pause',{}],['it was left paused over two minutes ago',{leftAgo:120.5}],
    ['the mark is from the future',{leftAgo:-60}]]){
    const page=open(options); await page.startUp();
    assert.equal(page.state().asks,0,'No ask when '+why);
  }
  for(const query of ['?guest','?preview']){
    const other=open({leftAgo:10,query});
    assert.equal(other.page.run('leftPausedLately()'),false,'A '+query.slice(1)+' page never asks');
    other.localStorage.setItem('adhd-player.left-paused','12345');
    other.page.run('emergencyPaused=true; noteLeftPaused(); emergencyPaused=false; noteLeftPaused()');
    assert.equal(other.localStorage.getItem('adhd-player.left-paused'),'12345','and never touches the mark of the player');
  }
  // A key command in the ask's answer is carried out, even when the answer came too late to pause.
  const keyed=open({leftAgo:10}); await keyed.startUp(); keyed.page.tick(3001);
  keyed.page.run("var done=[]; command=c=>done.push(c.cmd); answerAsk({cmd:'altc',start_paused:true})"); await settle();
  assert.equal(keyed.page.run('done.join()'),'altc');
  assert.equal(keyed.state().paused,false);
  // Leaving: the page notes the listener's pause, and clears the note when it leaves playing.
  const leaving=open(); await leaving.startUp();
  leaving.page.run('emergencyPause()'); leaving.page.fire('pagehide');
  const at=parseInt(leaving.localStorage.getItem('adhd-player.left-paused'));
  assert.ok(Date.now()-at<5000,'Left in the listener\'s pause: noted');
  await leaving.page.run('resumePlayback()'); await settle(); leaving.page.fire('pagehide');
  assert.equal(leaving.localStorage.getItem('adhd-player.left-paused'),null,'Left playing: no note');
  // A pause or a resume by click comes with no poll answer: the mark follows it at once.
  const clicked=open(); await clicked.startUp();
  clicked.page.run('emergencyPause()');
  assert.equal(clicked.localStorage.getItem('adhd-player.left-paused').split(' ')[1],clicked.page.run('PID'),'Paused by click: noted');
  await clicked.page.run('resumePlayback()'); await settle();
  assert.equal(clicked.localStorage.getItem('adhd-player.left-paused'),null,'Resumed by click: cleared');
  // A window that neither pauses nor sounds (it yielded, or waits for a track) leaves another window's mark alone.
  clicked.localStorage.setItem('adhd-player.left-paused',Date.now()+' other-page');
  clicked.page.run('X.audio.paused=true; noteLeftPaused()'); clicked.page.fire('pagehide');
  assert.match(clicked.localStorage.getItem('adhd-player.left-paused'),/ other-page$/,'Another page\'s mark stays');
  // A report that fails never keeps a poll or the goodbye from going.
  const broken=open(); await broken.startUp();
  broken.page.run("reportFields=()=>{ throw new Error('broken') }; var done=[]; command=c=>done.push(c.cmd); var sent=[]; "+
    "api=(url)=>{ sent.push(url); return sent.length>1?new Promise(()=>{}):Promise.resolve({cmd:'altc'}) }; realPoll()");
  await settle();
  assert.equal(broken.page.run('done.join()'),'altc','The poll still reaches the worker and carries out the key');
  assert.match(broken.page.run('sent[0]'),/^\/api\/cmd\?pid=[^&]+&playing=1&skim=shown$/,'A poll without its report');
  broken.page.fire('pagehide');
  assert.deepEqual(broken.page.byes().at(-1),{pid:broken.page.run('PID')},'and the goodbye goes, without a report');
  // Each poll keeps the mark fresh too: an exe that quits may not write it while it closes.
  const polling=open(); await polling.startUp();
  polling.page.run("emergencyPause(); var polls=0; api=(url)=>{ polls++; return polls>1?new Promise(()=>{}):Promise.resolve({cmd:null}) }; realPoll()");
  await settle();
  assert.ok(Date.now()-parseInt(polling.localStorage.getItem('adhd-player.left-paused'))<5000,'Paused: every poll notes it');
  polling.page.run("emergencyPaused=false; polls=0; realPoll()"); await settle();
  assert.equal(polling.localStorage.getItem('adhd-player.left-paused'),null,'Playing: every poll clears it');
  const stalled=open(); await stalled.startUp();
  stalled.page.run('X.audio.paused=true'); stalled.page.fire('pagehide');
  assert.equal(stalled.localStorage.getItem('adhd-player.left-paused'),null,'A stall is no pause of the listener\'s');
}
// Issue #96: a UI block whose file failed to load once is loaded again, at an address the browser has not seen (it
// remembers a failed module load for its address), after a back-off; nothing is imported while no version is known.
async function testFailedBlockLoadsAgain(){
  const page=gestureHarness();
  page.run(`
    var imports=[], versions=null, failNext=1;
    delete blocks['queue-view'];
    background=async()=>versions;
    importBlock=url=>{ imports.push(url); if(failNext>0){ failNext--; return Promise.reject(new Error('404')) } return Promise.resolve(playerBlocks[url.slice(4).split('.js')[0]]) };
  `);
  const check=async()=>{ page.run('checkBlocks()'); for(let i=0;i<4;i++) await settle() };
  const imports=()=>JSON.parse(page.run('JSON.stringify(imports)'));
  await check();
  assert.deepEqual(imports(),[],'No version known yet: nothing is imported');
  page.run("versions={'queue-view':'v1'}"); await check();
  assert.deepEqual(imports(),['/ui/queue-view.js?v=v1'],'The worker names a version: the block loads, and this load fails');
  await check();
  assert.equal(imports().length,1,'A failed load waits out its back-off');
  page.tick(2000); await check();
  assert.deepEqual(imports().at(-1),'/ui/queue-view.js?v=v1&r=1','then loads again at an address the browser has not seen');
  assert.equal(page.run("!!blocks['queue-view']"),true,'and the block is there');
  await check();
  assert.equal(imports().length,2,'A loaded block is not loaded again');
  // A failed upgrade keeps the old block on show; its retries wait 2 s, then 4 s, and never reuse an address.
  page.run("failNext=2; versions={'queue-view':'v2'}"); await check();
  assert.equal(imports().at(-1),'/ui/queue-view.js?v=v2','A new version loads at once');
  page.tick(2000); await check();
  assert.equal(imports().at(-1),'/ui/queue-view.js?v=v2&r=2','A retry never reuses an address of this window');
  page.tick(2000); await check();
  assert.equal(imports().length,4,'The second retry waits 4 s');
  page.tick(2000); await check();
  assert.equal(imports().at(-1),'/ui/queue-view.js?v=v2&r=3','and the old block stays on show meanwhile');
  assert.equal(page.run("!!blocks['queue-view']"),true);
  page.tick(60000); await check();
  assert.equal(imports().length,5,'Loaded: no more retries');
  // Another version while a back-off runs loads at once, with a fresh back-off.
  page.run("failNext=1; versions={'queue-view':'v3'}"); await check();
  page.run("versions={'queue-view':'v4'}"); await check();
  assert.deepEqual(imports().slice(-2),['/ui/queue-view.js?v=v3','/ui/queue-view.js?v=v4'],'Another version does not wait');
  // The worker goes away: no retry while /api/ui-blocks does not answer, and its first answer retries at once.
  page.run("failNext=1; versions={'queue-view':'v5'}"); await check();
  page.run('versions=null'); page.tick(120000); await check(); await check();
  assert.equal(imports().at(-1),'/ui/queue-view.js?v=v5','No retry while the worker is away');
  page.run("versions={'queue-view':'v5'}"); await check();
  assert.equal(imports().at(-1),'/ui/queue-view.js?v=v5&r=4','Its first answer retries');
  // ... at once, even when the back-off has not run out.
  page.run("failNext=1; versions={'queue-view':'v7'}"); await check();
  page.run('versions=null'); page.tick(500); await check();
  page.run("versions={'queue-view':'v7'}"); await check();
  assert.equal(imports().at(-1),'/ui/queue-view.js?v=v7&r=5','The worker is back: the retry does not wait out its back-off');
  // The retry number lives on the window, not on this generation of the page code: a newer generation never reuses it.
  page.run("globalThis.playerBlockRetry=41; failNext=1; versions={'queue-view':'v8'}"); await check();
  page.tick(2000); await check();
  assert.equal(imports().at(-1),'/ui/queue-view.js?v=v8&r=42','The number goes on from what the window used');
  // The back-off stops growing at a minute.
  page.run("failNext=8; versions={'queue-view':'v6'}"); await check();
  for(let i=0;i<7;i++){ page.tick(60000); await check() }
  const before=imports().length;
  page.tick(59000); await check();
  assert.equal(imports().length,before,'Within the minute: no retry');
  page.tick(1000); await check();
  assert.equal(imports().length,before+1,'A retry at least once a minute');
}
async function testWaitingForATrack(){
  // Issue #76: nothing is prepared and the worker has not named a track. The window says that it waits. This is the
  // wait after a track ends; after a skip the track left plays on and stays on show (issue #100,
  // testSkipKeepsTheTrackUntilTheNextSounds), and the window waits like this once it has stopped.
  const silentWorker=`
    q=[]; exploration=null;
    var answer;
    refill=()=>new Promise(resolve=>{ answer=next=>{ q=[...next]; resolve() } });
    var waitingPlay=nextTrack('end');
  `;
  const text=(page,id)=>page.dom.get(id).textContent;

  const page=gestureHarness(); await page.start();
  page.run(silentWorker);
  page.tick(1400);
  assert.equal(text(page,'title'),'Song a','A short wait changes nothing in the window');
  assert.equal(page.run('shownTrack()===cur'),true);
  page.tick(200);
  assert.equal(text(page,'title'),'Выбираю следующий трек…','After a second and a half the track that ended is no longer shown');
  assert.equal(text(page,'artist'),'');
  assert.equal(text(page,'status'),'Жду трек…');
  assert.equal(text(page,'elapsed'),'0:00');
  assert.equal(page.run('shownTrack()'),null,'The queue view and the algorithm panel draw no current track');
  assert.equal(page.run('cur.videoId'),'a','Only the display changes: the page still knows which track it left');
  page.run('like()'); await settle();
  assert.equal(page.run('X.audio.paused'),true,'The Like key does not start the track that ended again');
  assert.equal(page.events().some(e=>e.kind==='like'),false,'and rates nothing while no track is on show');
  page.tick(9000);
  assert.equal(text(page,'status'),'Жду трек · 10 с','From ten seconds on the status line says for how long');
  page.tick(200000);
  assert.equal(text(page,'status'),'Жду трек · 3 мин');
  page.run('answer([tracks[1]])'); await page.run('waitingPlay');
  assert.equal(page.run('cur.videoId'),'b');
  assert.equal(text(page,'title'),'Song b');
  assert.equal(text(page,'status'),'');
  assert.equal(page.run('trackWait'),null);
  page.tick(5000);
  assert.equal(text(page,'title'),'Song b','The wait leaves no timer behind');
  assert.equal(text(page,'status'),'');

  const quick=gestureHarness(); await quick.start();
  quick.run(silentWorker);
  quick.tick(1000);
  quick.run('answer([tracks[1]])'); await quick.run('waitingPlay');
  quick.tick(5000);
  assert.equal(text(quick,'title'),'Song b','A worker that answers within a second shows no waiting text');
  assert.equal(text(quick,'status'),'');

  // Issue #143: a pause takes the wait over. The track that was left stays out of the window and out of the speakers:
  // Resume asks the worker for the next track.
  const paused=gestureHarness(); await paused.start();
  paused.run(silentWorker);
  paused.tick(2000);
  assert.equal(text(paused,'title'),'Выбираю следующий трек…');
  paused.run('emergencyPause()'); paused.tick(5000);
  assert.equal(text(paused,'title'),'Выбираю следующий трек…','A pause does not bring back the track that was left');
  assert.equal(text(paused,'artist'),'');
  assert.equal(text(paused,'status'),'Экстренная пауза · Можно продолжить');
  assert.equal(paused.run('trackWait'),null);
  assert.equal(paused.run('shownTrack()'),null);
  paused.run('like()'); await settle();   // the Like key resumes during a pause
  assert.equal(paused.run('X.audio.paused'),true,'Resume does not play the track that was left again');
  assert.equal(paused.run('cur.videoId'),'a');
  paused.tick(1600);
  assert.equal(text(paused,'status'),'Жду трек…','Resume waits for the next track');
  paused.run('answer([tracks[1]])'); await settle();   // waitingPlay, the play() the pause stopped, never resolves
  assert.equal(paused.run('cur.videoId'),'b');
  assert.equal(text(paused,'title'),'Song b');
  assert.equal(paused.run('shownTrack()===cur'),true);
  assert.deepEqual(paused.events().map(e=>[e.kind,e.videoId]),[['end','a'],['start','b']],'The next track reports its start');

  // A pause right after a skip: the track the listener skipped, which played on, leaves the window and the speakers.
  const early=gestureHarness(); await early.start();
  early.run(silentWorker.replace("nextTrack('end')","nextTrack('early')"));
  early.tick(2000);
  assert.deepEqual([text(early,'title'),text(early,'status'),early.run('X.audio.paused')],['Song a','Следующий трек ещё не готов',false]);
  early.run('emergencyPause()'); early.tick(5000);
  assert.equal(text(early,'title'),'Выбираю следующий трек…','A pause during a skip shows no track');
  assert.equal(early.run('X.audio.paused'),true);
  early.run('resumePlayback()'); await settle();
  assert.equal(early.run('X.audio.paused'),true,'and Resume does not play the skipped track again');

  // A skip taken back within 200 ms (restoreAltx) brings the track back, so its wait for the next track ends there.
  // A pause right after that is an ordinary pause: Resume continues the restored track.
  const restored=gestureHarness(); await restored.start();
  restored.run(silentWorker.replace("var waitingPlay=nextTrack('end');",''));
  restored.run('var restoredAudio=X.audio; altx()'); restored.tick(100);
  restored.run('altx()'); restored.tick(50);
  assert.equal(restored.run('trackWait'),null,'Taking the skip back ends its wait for the next track');
  restored.run('emergencyPause()'); restored.tick(5000);
  assert.equal(text(restored,'title'),'Song a','A pause right after the skip was taken back keeps the restored track');
  assert.equal(text(restored,'status'),'Экстренная пауза · Можно продолжить');
  assert.equal(restored.run('trackLeft'),false);
  assert.equal(restored.run('shownTrack()===cur'),true);
  restored.run('var pausedAt=X.audio.currentTime; resumePlayback()'); await settle();
  assert.equal(restored.run('X.audio===restoredAudio&&!X.audio.paused'),true,'and Resume continues it');
  assert.equal(restored.run('X.audio.currentTime===pausedAt'),true,'from where it was paused');
  assert.equal(restored.run('cur.videoId'),'a');

  // Another window takes the wait over: the same, and the Like key starts nothing.
  const yielded=gestureHarness(); await yielded.start();
  yielded.run(silentWorker); yielded.tick(2000);
  yielded.run("api=async(url,body)=>{ calls.push({url,body}); return url==='/api/alive'?{active:'another'}:[] }");
  assert.equal(await yielded.run('yieldToActivePage()'),true); yielded.tick(5000);
  assert.equal(text(yielded,'title'),'Выбираю следующий трек…','Giving way does not bring back the track that was left');
  assert.equal(text(yielded,'status'),'Играет в другом окне · Это окно на паузе');
  yielded.run('like()'); await settle();
  assert.equal(yielded.run('X.audio.paused'),true,'The Like key does not start the track that was left');

  const down=gestureHarness(); await down.start();
  down.run("q=[]; exploration=null; refill=()=>Promise.reject(new Error('down')); nextTrack('end')");
  await settle();
  assert.equal(text(down,'status'),'Не удалось загрузить очередь · Пробую снова…');
  assert.equal(text(down,'title'),'Song a');
  for(let second=0;second<3;second++){ down.tick(1000); await settle() }
  assert.equal(text(down,'title'),'Выбираю следующий трек…','Retries are one wait: the window stops showing the track that ended');
  assert.equal(text(down,'status'),'Не удалось загрузить очередь…');
  for(let second=0;second<9;second++){ down.tick(1000); await settle() }
  assert.equal(text(down,'status'),'Не удалось загрузить очередь · 12 с');
  down.run("refill=async()=>{ q=[tracks[2]] }"); down.tick(1000); await settle();
  assert.equal(down.run('cur.videoId'),'c','The first answer ends the wait');
  assert.equal(text(down,'title'),'Song c');
  assert.equal(down.run('trackWait'),null);
}
async function testQueueLineFollowsPlayback(){
  // With nothing waiting in the queue the line in the corner speaks about the one track there is.
  const page=gestureHarness(); await page.start();
  const line=()=>page.dom.get('buffer').textContent;
  page.run('q=[]; exploration=null; showQueueLine()');
  assert.equal(line(),'Сейчас играет');
  page.run('emergencyPause()');
  assert.equal(line(),'Пауза','A pause is not called playing, at the moment of the pause');
  page.run('var heard=X.audio.listeners.playing; X.audio.listeners.playing=null; resumePlayback()');
  assert.equal(line(),'Не играет','A resume ends "Пауза" at once, and nothing is heard yet');
  page.run('X.audio.listeners.playing=heard; heard()'); await settle();
  assert.equal(line(),'Сейчас играет','and playing is named again as soon as the sound is back');
  page.run('q=[tracks[1]]; showQueueLine()');
  assert.notEqual(line(),'Сейчас играет','A waiting track is what the line names first');
}
async function testQueueHttpFailurePreservesReadyPlayback(){
  const page=gestureHarness(); await page.start();
  await page.run('refillPending');
  const before=page.run('JSON.stringify(q)');
  page.run(`
    selection={selection_trust:70};
    api=savedApi;
    var errorBodiesRead=0;
    fetch=async()=>({ok:false,status:503,json:async()=>{errorBodiesRead++;return {error:'busy'}}});
  `);
  await assert.rejects(page.run('refill()'),/HTTP 503/);
  assert.equal(page.run('JSON.stringify(q)'),before);
  assert.equal(page.run('selection.selection_trust'),70,'An HTTP failure must not replace selection state');
  assert.equal(page.run('errorBodiesRead'),0);
  assert.equal(page.run('X.audio.paused'),false,'A failed refill must leave the current audio playing');
  assert.equal(page.run('refillPending'),null);
  page.run("fetch=async()=>({ok:true,status:200,json:async()=>tracks.slice(1)})");
  await page.run('refill()');
  assert.equal(page.run('JSON.stringify(q)'),before,'The next successful refill recovers without duplicates');
}
/* ---- volume (dev/volume-flow.md, ADR-0009) ----
   The worker's volume owner decides every volume move; the page plays the gain it publishes, reports what sounds,
   keeps the store and draws the scale. The owner's rules have their own tests (tests/volume/). Here the worker is a
   stand-in that answers the volume routes (volumeHarness), and each test pins one rule of the page. */
const VOLUME_KEY='adhd-player.volume-flow';
const linear=db=>Math.pow(10,db/20);
const nearly=(a,b,what,eps=1e-6)=>assert(Number.isFinite(a)&&Math.abs(a-b)<=eps,`${what}: ${a} is not ${b}`);
// Every promise the page has in flight settles (the volume requests chain several).
async function drain(){ for(let i=0;i<3;i++) await new Promise(r=>setImmediate(r)) }
// What an older page's liveAdopt reads from the handed state (player.html before the volume owner).
const OLDER_PAGE_ADOPTS=['PID','q','cur','maxPos','picked','started','dwell','lastPos','halfskip','selection','exploration',
  'previewNext','guestCatalog','guestDeck','guestSerial','guestRefreshAt','refillRequest','settledTrack','W','S',
  'trackDetailId','timelineZoom','downloadState','emergencyPaused','emergencyResume','started_','playVersion',
  'raiseTimes','lastDrainAt','gainDb','lastDb','ceilingDb','trackLeft','guestFailed','moodTracks','moodReactions',
  'files','audio','generation','startSeek','local','audible','status','yielding','trackWait','retrying'];
// A page whose volume requests a stand-in for the worker answers. `store`: what an earlier run left in localStorage;
// `windows`: GET /api/volume; `oldWorker`: a worker from before the owner (the state and report routes answer 404).
// The state poll waits until the test answers it with state().
function volumeHarness(query='',{store=null,windows={volume:50,db:-12.04},oldWorker=false,native=false}={}){
  const storage=new Map(store?[[VOLUME_KEY,JSON.stringify(store)]]:[]);
  const w={states:[],reports:[],events:[],posts:[],all:[],writes:[],windows,oldWorker,held:null};
  const reply=(data,status=200)=>({ok:status<400,status,json:async()=>data});
  const fetch=(path,options={})=>{
    const body=options.body?JSON.parse(options.body):undefined;
    w.all.push({path,body});
    if(path.startsWith('/api/cmd')) return new Promise(()=>{});
    if(path.startsWith('/api/volume/state')){
      if(w.oldWorker) return Promise.resolve(reply({error:'no volume owner'},404));
      return new Promise(resolve=>w.states.push({token:decodeURIComponent(path.split('token=')[1]??''),resolve}));
    }
    if(path==='/api/volume/page'){
      w.reports.push(body);
      if(w.oldWorker) return Promise.resolve(reply({error:'no volume owner'},404));
      if(w.held) return new Promise(resolve=>w.held.push(()=>resolve(reply({ok:true}))));
      return Promise.resolve(reply({ok:true}));
    }
    if(path==='/api/volume'){ if(body) w.posts.push(body); return Promise.resolve(reply(w.windows)) }
    if(path==='/api/volume-event'){ w.events.push(body); return Promise.resolve(reply({})) }
    return Promise.resolve(reply([]));
  };
  const localStorage={getItem:k=>storage.has(k)?storage.get(k):null, removeItem:k=>storage.delete(k),
    setItem:(k,v)=>{ storage.set(k,String(v)); if(k===VOLUME_KEY) w.writes.push(JSON.parse(String(v))) }};   // writes: the volume store's
  const page=gestureHarness(query,null,native?{fetch,localStorage,ADHD_NATIVE_VOLUME:true}:{fetch,localStorage});
  page.run('volumeApi=(path,body)=>savedApi(path,body)');   // the volume requests go to the stand-in above
  return Object.assign(page,{w,
    async state(s){ const poll=w.states.shift(); assert(poll,'the page holds a state poll'); poll.resolve(reply(s)); await drain() },
    stored(){ return JSON.parse(storage.get(VOLUME_KEY)??'null') },
    gain(){ return page.run('gainDb') },
    volumes(){ return JSON.parse(page.run('JSON.stringify([...B.local.files.values()].map(a=>a.volume))')) },
    pid(){ return page.run('PID') },
    meter(){ const el=id=>page.run(`document.getElementById('${id}')`), m=el('volume-meter'), mine=el('volume-mine');
      return {hidden:m.hidden, windows:el('volume-windows').style.width, ours:el('volume-ours').style.width,
        heard:el('volume-heard').style.width, mine:mine.hidden?null:mine.style.left, now:m.getAttribute('aria-valuenow')} },
  });
}
const ownerState=(over={})=>({volume:'owner',token:'b00t0001-1',lead:false,leadPid:null,lastLeadPid:null,gainDb:null,
  levelDb:-20,levels:{dev:-20},raiseTimes:[],lastDrainAt:1000,windowsDb:-12.04,windowsPct:50,muted:false,deviceId:'dev',
  sounding:false,audible:false,routed:true,gesture:false,pending:null,system:true,now:2000,...over});
// Compatibility (and a new owner that follows the page): a tap adds a third of what is left up to the level (R5),
// the gain alone.
function tapGain(windowsDb,gain,level){
  const heard=windowsDb+gain, r=linear(heard-level);
  const up=Math.min(level-heard, level+20*Math.log10(r+(1-r)/3)-heard);
  return Math.min(0,gain+Math.min(up,-gain));
}

// Before the first state the page plays the gain it stored (never louder than the last run, V6) and says so in its
// first report, with its store; it draws no scale, since it knows no Windows volume yet.
async function testVolumeBeforeFirstState(){
  const page=volumeHarness('',{store:{gainDb:-14,ceilingDb:-20}});
  await drain();
  const first=page.w.reports[0];
  assert(first,'the page reports at once');
  assert.equal(first.appliedGainDb,-14,'the first report says the page plays its stored gain');
  assert.deepEqual(first.store,{gainDb:-14,ceilingDb:-20},'and carries the store');
  assert.equal(first.protocol,2); assert.equal(first.pid,page.pid()); assert.match(first.gen,/^[a-z0-9]{1,8}$/);
  assert.equal(page.w.states[0].token,'','the first state poll has no token, so the owner answers at once');
  assert.equal(page.meter().hidden,true,'no scale before a Windows volume is known');
  await page.start();
  assert(page.volumes().length>=2);
  for(const v of page.volumes()) nearly(v,linear(-14),'every prepared file plays at the stored gain');
  const loud=volumeHarness('',{store:{gainDb:6}}), quiet=volumeHarness('',{store:{gainDb:-90}});
  assert.equal(loud.gain(),0,'a stored gain over 0 dB plays at 0 dB');
  assert.equal(quiet.gain(),-40,'and one under the floor at -40 dB');
}

// The gain the owner leads with is the gain played, and the next report says so (the owner's up step waits for it).
async function testVolumeStateApplied(){
  const page=volumeHarness('',{store:{gainDb:-14}}); await page.start(); await drain();
  const pid=page.pid();
  await page.state(ownerState());   // the owner's first state: it follows until the report reaches it
  const reports=page.w.reports.length;
  await page.state(ownerState({token:'b00t0001-2',lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-12}));
  for(const v of page.volumes()) nearly(v,linear(-12),'every prepared file plays the published gain');
  assert.equal(page.w.reports.length,reports+1,'a new gain is reported at once');
  assert.equal(page.w.reports.at(-1).appliedGainDb,-12,'the report says the page plays it');
  await page.state(ownerState({token:'b00t0001-3',lead:false,lastLeadPid:pid,gainDb:-30}));
  assert.equal(page.gain(),-12,'a following owner leaves the gain where it is');
  await page.state(ownerState({token:'b00t0001-4',lead:true,leadPid:'another-window',lastLeadPid:'another-window',gainDb:-20}));
  for(const v of page.volumes()) nearly(v,linear(-20),'the gain the owner leads another window with is played too');
  page.run("B.local.prime([...tracks,{videoId:'e',queue_id:'q-e',audio_url:'/audio/e'}])");
  nearly(page.volumes().at(-1),linear(-20),'a file prepared later plays the same gain');
}

// One report in flight, later ones coalesced into one more; every 5 s while the music sounds, none while it does not.
async function testVolumeReportCadence(){
  const page=volumeHarness(); await page.start(); await drain();
  const r=page.w.reports.at(-1);
  assert.deepEqual(Object.keys(r).sort(),['appliedGainDb','gen','moment','pid','protocol','sounding','store']);
  assert.equal(r.sounding,true,'the track that started sounds');
  assert.deepEqual(Object.keys(r.moment).sort(),['at','playing','pos','queue_id','videoId']);
  assert.equal(r.moment.videoId,'a'); assert.equal(r.moment.queue_id,'q-a'); assert.equal(r.moment.playing,true);
  assert.equal(typeof r.moment.pos,'number'); assert.equal(typeof r.moment.at,'number');
  page.w.held=[];
  const before=page.w.reports.length;
  page.run('X.audio.listeners.seeked()');
  page.run('X.audio.listeners.seeked(); X.audio.listeners.seeked(); X.audio.listeners.seeked()');
  await drain();
  assert.equal(page.w.reports.length,before+1,'one report in flight at a time');
  const release=page.w.held; page.w.held=null; release.shift()(); await drain();
  assert.equal(page.w.reports.length,before+2,'the three that came meanwhile make one more report');
  const sounding=page.w.reports.length;
  for(let i=0;i<3;i++){ page.tick(5000); await drain() }
  assert.equal(page.w.reports.length,sounding+3,'a report every 5 s while the music sounds');
  page.run('X.audio.paused=true; X.audio.listeners.pause()'); await drain();
  assert.equal(page.w.reports.at(-1).sounding,false,'a pause is reported at once');
  assert.equal(page.w.reports.at(-1).moment.playing,false);
  const paused=page.w.reports.length;
  for(let i=0;i<3;i++){ page.tick(5000); await drain() }
  assert.equal(page.w.reports.length,paused,'no heartbeat while nothing sounds');
  page.run("X.audio.paused=false; X.audio.listeners.playing(); X.audio.listeners.waiting()"); await drain();
  assert.equal(page.w.reports.at(-1).sounding,false,'a track that waits for its data does not sound');
  page.run("X.audio.listeners.playing(); emergencyPaused=true; X.audio.listeners.seeked()"); await drain();
  assert.equal(page.w.reports.at(-1).sounding,false,'nor one under the emergency pause');
  // A file that does not sound never ends the track that does: prime() unloads the files it no longer wants
  // (pause, then emptied) while another one plays.
  page.run("emergencyPaused=false; X.audio.listeners.playing()"); await drain();
  page.run("var other=B.local.files.get('c'); other.listeners.pause(); other.listeners.emptied(); other.listeners.ended(); other.listeners.waiting()");
  page.run('X.audio.listeners.seeked()'); await drain();
  assert.deepEqual([page.w.reports.at(-1).sounding,page.w.reports.at(-1).moment?.videoId],[true,'a'],
    'events of a file that does not sound leave the sounding track alone');
}

// #319: the report's moment names the track that sounds. During a skip's hand-off (#100) the next track is named and
// prepared while the skipped one still sounds: the moment is the skipped one, never the named next one at 0 s, so a
// raise never likes a track the listener has not heard. A compatible tap likes the same track.
async function testVolumeMomentNamesTheSoundingTrack(){
  const page=volumeHarness(); await page.start(); await drain();
  page.run('cur=tracks[1]');   // the next track is named; its file has not played
  page.tick(5000); await drain();
  assert.equal(page.w.reports.at(-1).moment.videoId,'a','a heartbeat names the track that sounds, not the named next one');
  page.run('X.audio.listeners.waiting(); X.audio.listeners.playing()'); await drain();
  assert.deepEqual([page.w.reports.at(-1).moment.videoId,page.w.reports.at(-1).moment.queue_id],['a','q-a'],
    'the skipped track that stalls and plays on in the hand-off keeps its own queue occurrence');
  page.run('X.audio.listeners.seeked()'); await drain();
  assert.deepEqual([page.w.reports.at(-1).moment.videoId,page.w.reports.at(-1).moment.queue_id],['a','q-a']);
  page.run("var nextFile=B.local.files.get('b'); nextFile.paused=false; nextFile.listeners.playing()"); await drain();
  assert.deepEqual([page.w.reports.at(-1).moment.videoId,page.w.reports.at(-1).moment.queue_id],['b','q-b'],
    'once the next track sounds, the moment is that track');
  page.run("nextFile.listeners.emptied()"); await drain();
  assert.equal(page.w.reports.at(-1).moment,null,'a file that is unloaded sounds no more: no moment');

  const tap=volumeHarness('',{store:{gainDb:-14,ceilingDb:-20},windows:{volume:40,db:-16},oldWorker:true});
  await tap.start(); await drain();
  tap.run("cur=tracks[1]; command({cmd:'volup'})"); await drain();
  assert.deepEqual(tap.w.events.map(e=>[e.videoId,e.queue_id]),[['a','q-a']],'a tap in the hand-off likes the skipped track that sounds');
  tap.run('X.audio.listeners.ended()'); await drain();
  const gain=tap.gain();
  tap.run("command({cmd:'volup'})"); await drain();
  assert.equal(tap.w.events.length,1,'with nothing sounding a tap likes nothing');
  assert.equal(tap.gain(),gain,'and raises nothing');
}

// LIVE.handover tells the owner that this generation leaves, once, so it waits for the next one's hello (1 s at most)
// with no change of its own; a handover the host has to retry (a skip gesture is open) sends nothing.
async function testVolumeLeavingOnHandover(){
  const page=volumeHarness(); await page.start(); await drain();
  const gen=page.run('VOLUME_GEN'), before=page.w.reports.length;
  page.run('altxGesture={snapshot:{cur}}');
  assert.equal(page.run('LIVE.handover()'),null,'a handover during a skip gesture is put off');
  page.run('altxGesture=null'); await drain();
  assert.equal(page.w.reports.length,before,'and sends no leaving');
  assert.equal(page.run('!!LIVE.handover()'),true);
  await drain();
  const leaving=page.w.reports.slice(before).filter(r=>r.leaving);
  assert.equal(leaving.length,1,'one leaving report');
  assert.deepEqual([leaving[0].gen,leaving[0].pid,leaving[0].protocol],[gen,page.pid(),2],'for this generation');
  assert(!/\bvolumeSetting\b/.test(script),'nothing waits for a volume step of the page: the page makes none');
}

// An in-place swap between two generations of this code (M58): the new one takes over the track that sounds, the
// owner's state and its token, so its first report says the music sounds (the owner keeps heard through the swap,
// R7) and it shows the scale without waiting for the owner. That first report (the hello) goes out at once at the
// end of the new code (startVolume), with no tick: the owner keeps leading only until it comes.
async function testVolumeSwapKeepsWhatSounds(){
  const page=volumeHarness(); await page.start(); await drain();
  const pid=page.pid();
  await page.state(ownerState({lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-7}));
  const token=page.run('volumeToken');
  page.run(`(()=>{ var handed=LIVE.handover();
    volumeState=null; volumeToken=''; soundingTrack=null; reportBusy=false; reportAgain=false;   // a fresh generation
    poll=async()=>{};                                       // the command poll would spin on the stub api()
    LIVE.prev=handed;                                       // as the host gives it to the next generation
    liveAdopt(handed) })()`);
  await drain();
  const after=page.w.reports.length;
  page.run('startVolume()'); await drain();                 // the end of the new code; no tick, so no heartbeat
  page.run('LIVE.prev=null');
  const r=page.w.reports.slice(after).filter(x=>!x.leaving)[0];
  assert(r,'the new generation says hello at the end of its code, not with the heartbeat');
  assert.deepEqual([r.sounding,r.moment?.videoId,r.moment?.queue_id,r.appliedGainDb],[true,'a','q-a',-7],
    'its first report says the music sounds, which track, and the gain it plays');
  assert.equal(page.run('volumeToken'),token,'it waits on the token the old generation had');
  assert.equal(page.meter().hidden,false,'and shows the scale at once');
}

// The handed state serves an older page too (a revert): it adopts gainDb, lastDb, ceilingDb, raiseTimes (an array)
// and lastDrainAt (a number), and finds every other field it reads.
async function testV2HandoverServesAnOlderPage(){
  const page=volumeHarness(); await page.start(); await drain();
  const pid=page.pid();
  await page.state(ownerState({lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-7,levelDb:-19,windowsDb:-11,windowsPct:52,
    raiseTimes:[5000,6000],lastDrainAt:7000}));
  const handed=h=>JSON.parse(h.run(`(()=>{ const h=LIVE.handover(); return JSON.stringify({gainDb:h.gainDb,lastDb:h.lastDb,
    ceilingDb:h.ceilingDb,raiseTimes:h.raiseTimes,lastDrainAt:h.lastDrainAt,keys:Object.keys(h)}) })()`));
  const led=handed(page);
  assert.deepEqual([led.gainDb,led.lastDb,led.ceilingDb,led.raiseTimes,led.lastDrainAt],[-7,-11,-19,[5000,6000],7000]);
  assert.deepEqual(OLDER_PAGE_ADOPTS.filter(k=>!led.keys.includes(k)),[],'every field an older page adopts is handed over');
  const fresh=volumeHarness('',{store:{gainDb:-14,ceilingDb:-20}}); await fresh.start(); await drain();
  const unknown=handed(fresh);
  assert.deepEqual([unknown.gainDb,unknown.lastDb,unknown.ceilingDb,unknown.raiseTimes],[-14,null,-20,[]],
    'before the first state: the stored gain and level, and no Windows volume');
  assert.equal(typeof unknown.lastDrainAt,'number','an older page drains from a number');
}

// A page from before the owner hands over its own flow's values: the page plays its gain, and its level, raise times
// and drain time go into the store, which the first report brings to the owner. Its playing track sounds.
async function testV2AdoptsV1Handover(){
  const adopt=(page,older)=>page.run(`(()=>{ var handed=LIVE.handover();
    for(const k of ['volumeState','volumeToken','soundingTrack','volumeCompat','compatWindows','gainDb','lastDb','ceilingDb',
      'raiseTimes','lastDrainAt']) delete handed[k];
    Object.assign(handed,${JSON.stringify(older)});
    volumeState=null; volumeToken=''; soundingTrack=null;   // what a fresh generation of the code starts with
    poll=async()=>{};                                       // the command poll would spin on the stub api()
    liveAdopt(handed) })()`);
  const page=volumeHarness('',{store:{gainDb:-3,ceilingDb:-30,levels:{dev:-30,other:-25},deviceId:'dev'}});
  await page.start(); await drain();
  adopt(page,{gainDb:-9,lastDb:-10,ceilingDb:-20,raiseTimes:[111000],lastDrainAt:99000}); await drain();
  for(const v of page.volumes()) nearly(v,linear(-9),'the files play the older page\'s gain');
  const stored=page.stored();
  assert.deepEqual([stored.gainDb,stored.ceilingDb,stored.raiseTimes,stored.lastDrainAt],[-9,-20,[111000],99000]);
  assert.deepEqual(stored.levels,{other:-25},'the stored device\'s level gives way to the older page\'s newer one');
  page.run('reportVolume()'); await drain();
  const r=page.w.reports.at(-1);
  assert.deepEqual([r.appliedGainDb,r.store.ceilingDb,r.store.raiseTimes,r.store.lastDrainAt],[-9,-20,[111000],99000],
    'the first report brings them to the owner');
  assert.deepEqual([r.sounding,r.moment?.videoId,r.moment?.queue_id],[true,'a','q-a'],'the track it plays sounds');
  // A named track whose audio has not started is not paused either (issue #98): the older page's `started` says it has
  // not sounded, so nothing sounds until its 'playing' comes.
  const stuck=volumeHarness('',{store:{gainDb:-3}}); await stuck.start(); await drain();
  adopt(stuck,{gainDb:-3,started:false}); await drain();
  stuck.run('reportVolume()'); await drain();
  assert.deepEqual([stuck.w.reports.at(-1).sounding,stuck.w.reports.at(-1).moment],[false,null],
    'a track that has not started yet does not sound');
  stuck.run("X.audio.listeners.playing()"); await drain();
  const played=stuck.w.reports.at(-1);
  assert.deepEqual([played.sounding,played.moment?.videoId],[true,'a'],'until it plays');
  const unchanged=volumeHarness('',{store:{gainDb:-3,ceilingDb:-30,levels:{dev:-30},deviceId:'dev'}});
  await unchanged.start(); await drain();
  adopt(unchanged,{gainDb:-3,lastDb:-10,ceilingDb:-30,raiseTimes:[],lastDrainAt:99000}); await drain();
  assert.deepEqual(unchanged.stored().levels,{dev:-30},'the same level keeps the stored device\'s entry');
  const before=volumeHarness('',{store:{gainDb:-3}}); await before.start(); await drain();
  adopt(before,{}); await drain();
  for(const v of before.volumes()) nearly(v,1,'a page from before the volume flow played at full gain');
}

// An older worker (the state route answers 404): no report, no drain, the scale from GET /api/volume, and a tap
// raises the gain alone by a third toward the stored level, with a like. Never a POST /api/volume. Once the worker
// answers the state route, compatibility ends and the page reports.
async function testVolumeCompatMode(){
  const page=volumeHarness('',{store:{gainDb:-14,ceilingDb:-20},windows:{volume:40,db:-16},oldWorker:true});
  await drain(); await page.start(); await drain();
  assert.equal(page.run('volumeCompat'),true);
  const reports=page.w.reports.length;
  assert.deepEqual(page.meter(),{hidden:false,windows:'40%',ours:'40%',heard:(100*linear(-14)).toFixed(1)+'%',
    mine:Math.min(100,40*linear(-20+16)).toFixed(1)+'%',now:String(Math.round(40*linear(-14)))},'the scale from GET /api/volume');
  page.run("command({cmd:'volup'})"); await drain();
  const raised=tapGain(-16,-14,-20);
  nearly(page.gain(),raised,'a tap raises the gain by a third of what is left up to the stored level');
  for(const v of page.volumes()) nearly(v,linear(raised),'every file plays it');
  assert.deepEqual(page.w.events.map(e=>[e.level,e.direction,e.videoId,e.queue_id]),[[40,'up','a','q-a']],'one like');
  for(let i=0;i<120;i++){ page.tick(5000); await drain() }
  nearly(page.gain(),raised,'ten minutes later the gain is the same: no drain without the owner');
  assert.equal(page.w.reports.length,reports,'no report to an older worker');
  page.w.windows={volume:40,db:-6};
  page.run("command({cmd:'volup'})"); await drain();
  nearly(page.gain(),raised,'at the level a tap does nothing');
  assert.equal(page.w.events.length,1);
  page.w.windows={volume:40,db:-16};
  page.run("X.audio.paused=true; X.audio.listeners.pause(); command({cmd:'volup'})"); await drain();
  nearly(page.gain(),raised,'while paused a tap raises nothing (R5)');
  assert.equal(page.w.events.length,1,'and likes nothing');
  page.run('X.audio.paused=false; X.audio.listeners.playing()'); await drain();
  assert.deepEqual(page.w.posts,[],'the page never sets the Windows volume');
  page.w.oldWorker=false; page.tick(5000); await drain();
  await page.state(ownerState());
  assert.equal(page.run('volumeCompat'),false,'the new worker answers: compatibility ends');
  assert(page.w.reports.length>reports,'and the page reports to its owner');
}

// A guest plays the stored gain, as before the owner, and takes no part: nobody leads it, and at full gain it would
// play up to 40 dB over the listener's level on the same output (the owner 2026-12-04: never louder than that level).
// A preview keeps its stored gain for the layout and draws no scale. Neither asks for a state, reports or writes the
// store.
async function testVolumeGuestAndPreview(){
  const guest=volumeHarness('?guest',{store:{gainDb:-20,ceilingDb:-20}}); await drain();
  guest.run('B.local.prime([tracks[0],tracks[1]])');
  for(const v of guest.volumes()) nearly(v,linear(-20),'a guest\'s files play at the stored gain, never louder');
  guest.run("command({cmd:'volup'})"); await drain();
  for(const v of guest.volumes()) nearly(v,linear(-20),'a tap raises nothing for a guest');
  guest.run(`(()=>{ var handed=LIVE.handover(); handed.gainDb=-15; poll=async()=>{}; liveAdopt(handed) })()`); await drain();
  for(const v of guest.volumes()) nearly(v,linear(-15),'a guest swapped in place plays the gain it played before');
  // A guest's own file plays for a while: it still reports nothing. A guest becomes the active page, and the owner
  // would lead it from a report, yet it holds no state poll and never plays the gains the owner publishes, so every
  // drain step would make it quieter and a tap's gain would never sound (V9).
  guest.run("var f=B.local.files.get('a'); f.paused=false; f.listeners.playing()"); await drain();
  guest.tick(5000); await drain();
  assert.deepEqual(guest.w.all.filter(c=>c.path.startsWith('/api/volume')),[],'a guest asks nothing about the volume');
  assert.deepEqual(guest.w.writes,[],'and writes no store');
  const fresh=volumeHarness('?guest'); await drain();
  fresh.run('B.local.prime([tracks[0]])');
  for(const v of fresh.volumes()) nearly(v,1,'with nothing stored (a fresh install) a guest plays at full gain');
  const preview=volumeHarness('?preview',{store:{gainDb:-20}}); await drain();
  assert.equal(preview.gain(),-20,'a preview keeps the stored gain');
  preview.run('applyGain(-5)'); await drain();
  assert.equal(preview.meter().hidden,true,'and draws no scale');
  assert.deepEqual(preview.w.all.filter(c=>c.path.startsWith('/api/volume')),[],'nor asks about the volume');
  assert.deepEqual(preview.w.writes,[]);
}

// The page never sets the Windows volume and never waits on it (ADR-0009): across states, a handover, compatibility
// and taps no request is a POST /api/volume or a GET /api/volume-wait.
async function testNoVolumeWritesFromThePage(){
  const page=volumeHarness('',{store:{gainDb:-14,ceilingDb:-20},windows:{volume:40,db:-16}}); await page.start(); await drain();
  const pid=page.pid();
  await page.state(ownerState({lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-13}));
  page.run("command({cmd:'volup'})"); await drain();
  await page.state(ownerState({token:'b00t0001-2',lead:false,lastLeadPid:pid,windowsDb:-16,windowsPct:40}));
  page.run("command({cmd:'volup'})"); await drain();
  page.run('LIVE.handover()'); await drain();
  page.w.oldWorker=true; page.w.states.shift().resolve({ok:false,status:404,json:async()=>({})}); await drain();
  page.run("command({cmd:'volup'})"); await drain();
  assert(page.w.events.length>=2,'the taps were made');
  assert.deepEqual(page.w.posts,[],'no POST /api/volume');
  assert.deepEqual(page.w.all.filter(c=>c.path.startsWith('/api/volume-wait')),[],'no wait on the Windows volume');
}

// The scale: Windows (dim) and what is heard after the gain (bright), the listener's level as the white mark.
async function testVolumeScaleFromState(){
  const page=volumeHarness(); await page.start(); await drain();
  const pid=page.pid();
  await page.state(ownerState({lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-6,levelDb:-20,windowsDb:-16,windowsPct:40}));
  assert.deepEqual(page.meter(),{hidden:false,windows:'40%',ours:'40%',heard:(100*linear(-6)).toFixed(1)+'%',
    mine:(40*linear(-4)).toFixed(1)+'%',now:String(Math.round(40*linear(-6)))});
  await page.state(ownerState({token:'b00t0001-2',lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-6,levelDb:null,windowsDb:-16,windowsPct:40}));
  assert.equal(page.meter().mine,null,'no level: no mark');
  await page.state(ownerState({token:'b00t0001-3',lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-6,levelDb:-8,windowsDb:-16,windowsPct:40}));
  assert.equal(page.meter().mine,(Math.min(100,40*linear(8))).toFixed(1)+'%','a level over the scale\'s end: the mark at its end');
  // While the owner follows (another window or an older page is active, or a swap is under way) no gain comes, but
  // the bar still mirrors the Windows volume at once (H5).
  await page.state(ownerState({token:'b00t0001-4',lead:false,lastLeadPid:pid,gainDb:null,levelDb:-20,windowsDb:-22,windowsPct:30}));
  assert.deepEqual(page.meter(),{hidden:false,windows:'30%',ours:'30%',heard:(100*linear(-6)).toFixed(1)+'%',
    mine:(30*linear(2)).toFixed(1)+'%',now:String(Math.round(30*linear(-6)))},'a state that does not lead redraws the scale');
  await page.state(ownerState({token:'b00t0001-5',lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-6,windowsDb:null,windowsPct:null,system:false}));
  assert.equal(page.meter().hidden,true,'no Windows volume (portable, no device): no scale');
}

// Inside an exe that draws the volume strip itself (#425), the page never shows its own strip, whatever the state says,
// but keeps applying the gain the owner leads with. Without the shell's word (an older exe, a browser) it draws it.
async function testVolumeStripLeftToTheExe(){
  const page=volumeHarness('',{native:true}); await page.start(); await drain();
  const pid=page.pid();
  await page.state(ownerState({lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-6,levelDb:-20,windowsDb:-16,windowsPct:40}));
  assert.equal(page.meter().hidden,true,'the exe draws the strip: the page keeps its own hidden');
  for(const v of page.volumes()) nearly(v,linear(-6),'and still plays the gain the owner leads with');
  await page.state(ownerState({token:'b00t0001-2',lead:false,lastLeadPid:pid,gainDb:null,windowsDb:-22,windowsPct:30}));
  assert.equal(page.meter().hidden,true,'also when the Windows volume moves');
  const plain=volumeHarness(); await plain.start(); await drain();
  await plain.state(ownerState({lead:true,leadPid:plain.pid(),lastLeadPid:plain.pid(),gainDb:-6,windowsDb:-16,windowsPct:40}));
  assert.equal(plain.meter().hidden,false,'without the shell\'s word the page draws its strip');
}

// While the owner leads it answers taps itself: a volup that reaches the page then is a race and changes nothing. A
// following owner hands the tap to the page, which raises the gain alone from the owner's Windows and level.
async function testVolupWhileLedIsIgnored(){
  const page=volumeHarness('',{store:{gainDb:-14,ceilingDb:-20}}); await page.start(); await drain();
  const pid=page.pid();
  await page.state(ownerState({lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-14,levelDb:-20,windowsDb:-16,windowsPct:40}));
  const asked=page.w.all.length;
  page.run("command({cmd:'volup'})"); await drain();
  assert.equal(page.gain(),-14,'no gain change while the owner leads');
  assert.deepEqual(page.w.all.slice(asked),[],'and no request');
  await page.state(ownerState({token:'b00t0001-2',lead:false,lastLeadPid:pid,levelDb:-22,windowsDb:-16,windowsPct:40}));
  page.run("command({cmd:'volup'})"); await drain();
  nearly(page.gain(),tapGain(-16,-14,-22),'a following owner\'s tap: the gain alone, toward the owner\'s level');
  assert.equal(page.w.events.length,1,'with a like');
  assert.deepEqual(page.w.all.filter(c=>c.path==='/api/volume'),[],'from the published Windows volume, not a read');
}

// Only the page the owner leads, or led last while it follows, writes the store: never a fresh owner's empty state
// or another window's.
async function testVolumeStoreWrittenOnlyByTheLeader(){
  const page=volumeHarness('',{store:{gainDb:-14,ceilingDb:-20,levels:{dev:-20},deviceId:'dev'}}); await page.start(); await drain();
  const pid=page.pid();
  await page.state(ownerState({lead:false,levels:{},levelDb:null}));
  await page.state(ownerState({token:'b00t0001-2',lead:true,leadPid:'another-window',lastLeadPid:'another-window',gainDb:-10,levels:{dev:-30},levelDb:-30}));
  assert.deepEqual(page.w.writes,[],'a fresh owner and another window write nothing');
  await page.state(ownerState({token:'b00t0001-3',lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-12,levels:{dev:-18,usb:-25},levelDb:-18,
    raiseTimes:[4000],lastDrainAt:5000,windowsDb:-11,deviceId:'dev'}));
  assert.deepEqual(page.stored(),{gainDb:-12,ceilingDb:-18,levels:{dev:-18,usb:-25},raiseTimes:[4000],lastDrainAt:5000,windowsDb:-11,deviceId:'dev'},
    'the leader stores the owner\'s values with the gain it plays');
  const writes=page.w.writes.length;
  await page.state(ownerState({token:'b00t0001-4',lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-12,levels:{dev:-18,usb:-25},levelDb:-18,
    raiseTimes:[4000],lastDrainAt:5000,windowsDb:-11,deviceId:'dev'}));
  assert.equal(page.w.writes.length,writes,'the same values are not written again');
  await page.state(ownerState({token:'b00t0001-5',lead:false,leadPid:null,lastLeadPid:pid,gainDb:null,levels:{dev:-16,usb:-25},levelDb:-16,
    raiseTimes:[4000,9000],lastDrainAt:5000,windowsDb:-11,deviceId:'dev'}));
  assert.deepEqual([page.stored().gainDb,page.stored().ceilingDb,page.stored().levels],[-12,-16,{dev:-16,usb:-25}],
    'the page that led last stores the levels a follow settled, with its own gain');
}

// A state that reaches a generation the host has retired changes nothing: the files belong to the newer page.
async function testVolumeLateStateForARetiredGeneration(){
  const page=volumeHarness('',{store:{gainDb:-14}}); await page.start(); await drain();
  const pid=page.pid();
  page.run('LIVE.alive=()=>false');
  await page.state(ownerState({lead:true,leadPid:pid,lastLeadPid:pid,gainDb:-30}));
  for(const v of page.volumes()) nearly(v,linear(-14),'no file plays a gain sent to the retired page');
  assert.deepEqual(page.w.writes,[]);
}

// An answer that is not a state (the page tests' default api() answers [] at once) parks the poll for 3 s.
async function testVolumeInvalidStateParks(){
  const page=volumeHarness(); await drain();
  await page.state([]);
  assert.equal(page.w.states.length,0,'no new poll at once');
  page.tick(2999); await drain();
  assert.equal(page.w.states.length,0);
  page.tick(1); await drain();
  assert.equal(page.w.states.length,1,'the next poll 3 s later');
  await page.state({error:'busy'});
  page.tick(3000); await drain();
  assert.equal(page.w.states.length,1);
}

// A state from another owner (the worker restarted: the token's first part changed) makes a report at once, so the
// new owner leads without waiting for the heartbeat. The same owner's next state does not.
async function testVolumeOwnerRestartReports(){
  const page=volumeHarness(); await drain();
  await page.state(ownerState({token:'aaaa0001-1'}));
  await page.state(ownerState({token:'aaaa0001-2'}));
  const same=page.w.reports.length;
  await page.state(ownerState({token:'aaaa0001-3'}));
  assert.equal(page.w.reports.length,same,'the same owner: no report');
  assert.equal(page.w.states[0].token,'aaaa0001-3','the poll holds the last token');
  await page.state(ownerState({token:'bbbb0002-1'}));
  assert.equal(page.w.reports.length,same+1,'a new owner: a report at once');
}
// The exe carries no ffmpeg (docs/adr/0002). The row is silent while one works, shows an installation, and says
// when a system ffmpeg does not fit; the choice is made in the tray (#563), never by a click in the window.
async function testFfmpegRow(){
  const player=gestureHarness();
  const row=()=>player.dom.get('ffmpeg-row');
  player.run("renderFfmpeg({state:'ok',source:'system',version:'9.1',needs:'5.0'})");
  assert.equal(row().hidden,true,'A working ffmpeg is not mentioned');
  player.run("renderFfmpeg({state:'installing',installing:'system',needs:'5.0'})");
  assert.equal(row().hidden,false);
  assert.equal(row().textContent,'ffmpeg · ставлю последнюю версию…');
  player.run("renderFfmpeg({state:'installing',installing:'folder',progress:45,needs:'5.0'})");
  assert.equal(row().textContent,'ffmpeg · качаю копию в папку плеера… 45%');
  player.run("renderFfmpeg({state:'question',source:'system',version:'4.2.7',reason:'old',needs:'5.0',path:'C:/tools/ffmpeg.exe'})");
  assert.equal(row().dataset.state,'question');
  assert.equal(row().textContent,'ffmpeg 4.2.7 устарел (нужен 5.0+). Выбери в трее.');
  assert.equal(row().title,'C:/tools/ffmpeg.exe');
  player.run("renderFfmpeg({state:'question',source:'system',version:'6.0',reason:'no_ffprobe',needs:'5.0',error:'system_install_failed'})");
  assert.equal(row().textContent,'рядом с ffmpeg 6.0 нет ffprobe. Не получилось поставить. Выбери в трее.');
  player.run("renderFfmpeg({state:'missing',needs:'5.0',error:'download_failed'})");
  assert.equal(row().textContent,'ffmpeg не найден, новые треки не скачать. Не получилось скачать. Выбери в трее.');
  player.run("renderFfmpeg({state:'question',source:'system',version:'4.2.7',reason:'old',needs:'5.0',installable:false})");
  assert.equal(row().textContent,'ffmpeg 4.2.7 устарел (нужен 5.0+). Поставь новый своим пакетным менеджером.','Off Windows nothing is installed for them');
  player.run("renderFfmpeg({state:'ok',source:'folder',version:'9.1',needs:'5.0'})");
  assert.equal(row().hidden,true);
  assert.equal(row().textContent,'');
  // It arrives with the other status rows.
  await player.run("api=async()=>({input_tokens:0,last_minute_input_tokens:0,pending_requests:0,drive_tracks:1,ffmpeg:{state:'installing',installing:'system'}}); refreshJevUsage()");
  assert.equal(row().hidden,false);
}
// Issue #563 (the owner's rule: no function is offered twice): what the tray menu does, signing in to Drive and
// choosing ffmpeg, is never also a click target in the window, in any state of those rows, and no page code asks
// the worker for it.
async function testNoWindowClickForWhatTheTrayDoes(){
  const player=gestureHarness();
  const clickable=id=>{ const el=player.dom.get(id); return typeof el.onclick==='function'||el.children.some(c=>c.tagName==='BUTTON'||typeof c.onclick==='function') };
  const usage=extra=>player.run('api=async()=>({input_tokens:0,last_minute_input_tokens:0,pending_requests:0,drive_tracks:3,'+extra+'}); refreshJevUsage()');
  player.run("$('drive-tracks').onclick=()=>{}");   // as an older version of the block left it
  for(const archive of [{tracks:3,auth:'expired'},{tracks:3,auth:'expired',needs_client:true},{tracks:3,auth:'expired',reconnecting:true},{tracks:3,auth:'ok'}]){
    await usage('drive_archive:'+JSON.stringify(archive));
    assert.equal(clickable('drive-tracks'),false,'The Drive row is text only: '+JSON.stringify(archive));
  }
  for(const tool of [{state:'missing',needs:'5.0'},{state:'question',version:'4',reason:'old',needs:'5.0'},{state:'installing',installing:'folder'}]){
    player.run('renderFfmpeg('+JSON.stringify(tool)+')');
    assert.equal(clickable('ffmpeg-row'),false,'The ffmpeg row is text only: '+tool.state);
  }
  const code=[html,...fs.readdirSync(uiDir).filter(f=>f.endsWith('.js')).map(f=>fs.readFileSync(path.join(uiDir,f),'utf8'))].join('\n');
  for(const route of ['/api/drive-login','/api/ffmpeg']) assert(!code.includes(route),'The page never asks for what the tray does: '+route);
}
async function testJevUsageRefresh(){
  const player=gestureHarness();
  const label=player.dom;
  player.run(`
    var releaseUsage;
    api=url=>{calls.push(url); return new Promise(resolve=>{releaseUsage=resolve})};
  `);
  const pending=player.run('refreshJevUsage()');
  await player.run('refreshJevUsage()');
  assert.equal(player.run('calls.length'),1);
  assert.equal(player.run('calls[0]'),'/api/jev-usage');
  player.run('releaseUsage({input_tokens:5000,last_minute_input_tokens:200,pending_requests:1,drive_tracks:1265,drive_archive:{tracks:1265,mbps:11.4,tracks_per_second:0.48,window_seconds:60}})');
  await pending;
  assert.equal(label.get('drive-tracks').hidden,false);
  assert.equal(label.get('drive-tracks').textContent,'Drive · 1,265 tracks · 11.4 Mbps · 0.48 tr/s');
  assert.match(label.get('drive-tracks').title,/Google Drive.*60s upload speed/);
  assert.equal(label.get('jev-spend').textContent,'Jev ≈$0.000210 · 5,000 tokens · 200 last min · balance n/a');
  assert.match(label.get('jev-spend').title,/pending reports: 1/);
  assert.match(label.get('jev-spend').title,/account balance: unavailable/,'An estimate is never shown as a balance');
  await player.run("api=async()=>{throw Error('offline')}; refreshJevUsage()");
  assert.equal(label.get('drive-tracks').hidden,true);
  assert.equal(label.get('jev-spend').textContent,'Jev · usage unavailable');
  await player.run('api=async()=>({input_tokens:0,last_minute_input_tokens:0,pending_requests:0,drive_tracks:1}); refreshJevUsage()');
  assert.equal(label.get('drive-tracks').hidden,false);
  assert.equal(label.get('drive-tracks').textContent,'Drive · 1 track');
  assert.equal(label.get('jev-spend').textContent,'Jev ≈$0.000000 · 0 tokens · balance n/a');
  await player.run('api=async()=>({input_tokens:0,last_minute_input_tokens:0,pending_requests:0,drive_tracks:0}); refreshJevUsage()');
  assert.equal(label.get('drive-tracks').hidden,false);
  assert.equal(label.get('drive-tracks').textContent,'Drive · 0 tracks');
  // An expired Google login is a red row that says to sign in from the tray (#563). A login the player has no OAuth
  // client for (rclone made it with its shared client) says what is missing instead.
  const driveRow=archive=>player.run('api=async()=>({input_tokens:0,last_minute_input_tokens:0,pending_requests:0,drive_tracks:3,drive_archive:'+JSON.stringify(archive)+'}); refreshJevUsage()');
  await driveRow({tracks:3,auth:'expired'});
  assert.equal(label.get('drive-tracks').textContent,'Drive · вход истёк — войди в трее');
  assert.equal(label.get('drive-tracks').dataset.state,'expired');
  assert.match(label.get('drive-tracks').title,/tray menu/);
  await driveRow({tracks:3,auth:'expired',needs_client:true});
  assert.equal(label.get('drive-tracks').textContent,'Drive · для входа нужен файл клиента OAuth');
  assert.match(label.get('drive-tracks').title,/oauth-client\.json/);
  await driveRow({tracks:3,auth:'expired',needs_client:true,reconnecting:true});
  assert.equal(label.get('drive-tracks').textContent,'Drive · вход: подтверди в браузере…');
  await driveRow({tracks:3,auth:'ok'});
  assert.equal(label.get('drive-tracks').textContent,'Drive · 3 tracks');
  assert.equal(label.get('drive-tracks').dataset.state,undefined);
  // Issue #430: no new recording for days while recordings wait is said in the row, not hidden behind the count.
  await driveRow({tracks:54778,auth:'ok',mbps:0,tracks_per_second:0,window_seconds:60,
                  stalled:{days:24,since:Date.UTC(2026,11,7,12)/1000,error:'RouteAcquisitionUnknown'}});
  assert.equal(label.get('drive-tracks').textContent,'Drive · 54,778 tracks · новых нет 24 дн.');
  assert.equal(label.get('drive-tracks').dataset.state,'stalled');
  assert.match(label.get('drive-tracks').title,/since \S*2026\S*, while recordings wait.*last error: RouteAcquisitionUnknown/);
  await driveRow({tracks:54778,auth:'ok',stalled:null});
  assert.equal(label.get('drive-tracks').textContent,'Drive · 54,778 tracks','A recording arrived: the row is plain again');
  assert.equal(label.get('drive-tracks').dataset.state,undefined);
  await driveRow({tracks:3,auth:'expired',stalled:{days:2,since:0,error:null}});
  assert.equal(label.get('drive-tracks').textContent,'Drive · вход истёк — войди в трее','An expired login is said first');
  player.run(`
    renderCodexUsage({input_tokens:5000,cached_input_tokens:4000,output_tokens:30,runs:1,usage_unknown:0,
      quota:{windows:[{remaining_percent:86,window_minutes:10080}],credit_balance:'0'}});
  `);
  assert.equal(label.get('codex-spend').textContent,'Codex · 86% weekly left · 5,030 player tokens');
  assert.match(label.get('codex-spend').title,/cached input: 4,000.*account credits: 0/);
}
async function testTrackCardShape(){
  const player=gestureHarness(); await player.start();
  const shape=(w,h,o)=>player.run(`trackCardShape(${w},${h}${o?','+o:''})`);
  assert.equal(shape(300,200),'full');
  assert.equal(shape(126,92),'full');
  assert.equal(shape(300,40),'row','Short wide strips keep one line');
  assert.equal(shape(300,20),'none');
  assert.equal(shape(30,200),'vertical','Thin tall strips turn the text sideways');
  assert.equal(shape(12,200),'none','Below 16 px nothing readable fits');
  assert.equal(shape(60,100),'none');
  assert.equal(shape(80,200,'{fullWidth:76}'),'full');
  player.run(`var card=document.createElement('li'); orientCard(card,'vertical')`);
  assert.equal(player.run('card.dataset.orient'),'vertical');
  player.run(`orientCard(card,'full')`);
  assert.equal(player.run('card.dataset.orient'),undefined,'A full card drops the sliver orientation');
  assert(html.includes('.track-row[data-inside]{position:absolute;container:track-column / size;background:#090909b8;overflow:clip;padding:7px 9px;border-radius:8px}'),'Cards are rounded');
  assert(html.includes('writing-mode:vertical-rl'));
}
async function testTimelineZoom(){
  const time=gestureHarness(); await time.start();
  time.run(`
    q=[{...tracks[1],duration_s:200,bet_score:.2}];
    selection={selection_trust:70,selection_depth:1,selection_metrics:{}};
    X.seek(0); fit();
    var band=(id,name)=>Number(chartNodes.get('q:q-'+id).segment.getAttribute(name));
  `);
  assert.equal(time.dom.get('timeline-zoom').hidden,true,'One waiting track keeps the plain timeline');
  time.run('zoomTimeline(1)');
  assert.equal(time.run('timelineZoom'),1,'Zoom is not available with one waiting track');
  time.run(`q=[{...tracks[1],duration_s:200,bet_score:.2},{...tracks[2],duration_s:200,bet_score:.5}]; fit()`);
  assert.equal(time.dom.get('timeline-zoom').hidden,false,'Zoom appears with more than one waiting track');
  assert.equal(time.dom.get('zoom-level').textContent,'1×');
  assert.equal(time.dom.get('zoom-out').disabled,true);
  const before={a:time.run("band('a','width')"),c:time.run("band('c','width')"),total:time.run("band('a','width')+band('b','width')+band('c','width')")};
  const plot=time.run('chartTimeline.right-chartTimeline.left');
  // The owner 2026-12-08: a fixed seconds-to-pixels scale; what does not fit is clipped at the left, never squeezed.
  assert(Math.abs(time.run("band('b','width')")-time.run('chartTimeline.items[1].seconds*TIMELINE_PX_PER_SECOND'))<.01,'Unzoomed tracks keep the fixed scale');
  assert(before.total<=plot+.01,'The timeline never overflows the plot');
  time.run('zoomTimeline(1); zoomTimeline(1)');
  assert.equal(time.run('timelineZoom'),2);
  assert.equal(time.dom.get('zoom-level').textContent,'2×');
  const zoomedA=time.run("band('a','width')");
  assert(zoomedA>before.a*1.5,'Zooming in widens the current track');
  assert(time.run("band('c','width')")<before.c,'The far end of the queue is clipped');
  assert(time.run("band('a','x')+band('a','width')")<=time.run('chartTimeline.right')+.01,'Nothing passes the right edge');
  assert(time.run("Math.min(band('a','x'),band('b','x'),band('c','x'))")>=time.run('chartTimeline.left')-.01,'Nothing passes the left edge');
  assert.equal(time.run('X.audio.paused'),false,'Zoom never touches playback');
  time.run('$("queue-plot").onwheel({ctrlKey:true,deltaY:100,preventDefault(){}})');
  assert.equal(time.run('timelineZoom'),1.5,'Ctrl+wheel zooms out');
  time.run('$("queue-plot").onwheel({ctrlKey:false,deltaY:100,preventDefault(){ throw Error("plain scroll kept") }})');
  assert.equal(time.run('timelineZoom'),1.5,'Plain wheel scrolls as usual');
  time.run('zoomTimeline(-1); zoomTimeline(-1)');
  assert(Math.abs(time.run("band('a','width')+band('b','width')+band('c','width')")-before.total)<.01,'Back at 1× the same tracks show again');
}
async function testTrackPageFlip(){
  const player=gestureHarness(); await player.start();
  player.run(`
    var flips=[];
    $('track-line').animate=(frames,options)=>{
      const effect={frames,options,cancelled:false,cancel(){ this.cancelled=true }};
      flips.push(effect); return effect;
    };
  `);
  assert.equal(player.run('flips.length'),0,'The first track appears without a flip');
  player.run("nextTrack('end'); fit()");
  assert.equal(player.run('flips.length'),1,'A natural advance turns the page');
  assert.match(player.run('flips[0].frames[0].transform'),/rotateY\(-80deg\)/);
  assert.equal(player.run('flips[0].options.duration'),280);
  assert.equal(player.run('X.audio.paused'),false,'The flip never holds audio');
  player.run('altx(); fit()');
  assert.equal(player.run('flips.length'),2,'A manual skip turns the page');
  assert.equal(player.run('flips[0].cancelled'),true,'A newer flip replaces the one in flight');
  player.run('altx(); fit()');
  assert.equal(player.run('flips.length'),3,'Undoing Alt+X turns the page back');
  assert.match(player.run('flips[2].frames[0].transform'),/rotateY\(80deg\)/);
  assert.equal(player.run('flips[1].cancelled'),true);
  player.run("window.matchMedia=()=>({matches:true}); nextTrack('end'); fit()");
  assert.equal(player.run('flips.length'),3,'Reduced motion shows no flip');
  assert.equal(player.run('flips[2].cancelled'),true,'and clears the one in flight');
}
async function testListSlideRunsVertically(){
  // The owner 2026-12-08: in the playlist the slide runs vertically, from below, a little more visibly.
  const player=gestureHarness(); await player.start();
  player.run(`
    var effects=[];
    $('queue-plot').animate=(frames,options)=>{ const effect={frames,options,cancel(){}}; effects.push(effect); return effect };
    var realListLayout=listLayout; listLayout=()=>true; fit(); altx(); fit();
  `);
  assert.equal(player.run('effects.length'),2);
  assert.equal(player.run('effects[1].frames[0].translate'),'0 18px');
  assert.equal(player.run('effects[1].frames[0].opacity'),.6);
  player.run('listLayout=realListLayout; listMode=false; fit()');
  await player.run('eventDelivery'); await settle();
}
async function testAltXChartTransition(){
  const player=gestureHarness(); await player.start();
  player.run(`
    var effects=[];
    $('queue-plot').animate=(frames,options)=>{
      const effect={frames,options,cancelled:false,cancel(){ this.cancelled=true }};
      effects.push(effect); return effect;
    };
    fit(); altx(); fit();
  `);
  assert.equal(player.run('cur.videoId'),'b');
  assert.equal(player.run('X.audio.paused'),false,'Chart motion does not hold the ready file');
  assert.equal(player.run('effects.length'),2);
  assert.equal(player.run('effects[0].cancelled'),true);
  assert.equal(player.run('effects[1].frames[0].translate'),'-12px 0');
  player.run('altx(); fit()');
  assert.equal(player.run('effects[1].cancelled'),true);
  assert.equal(player.run('X.pos()'),44,'Double Alt+X cancels the motion and still seeks');
  player.run("nextTrack('end'); fit()");
  assert.equal(player.run('effects.length'),2,'Natural advance stays static');
  await player.run('eventDelivery'); await settle();

  const loading=player.run(`
    q=[]; var releaseNext;
    api=(url,body)=>url.startsWith('/api/next')?new Promise(resolve=>{releaseNext=resolve}):Promise.resolve({});
    altx();
  `);
  player.run('fit()');
  assert.equal(player.dom.get('buffer').textContent,'Выбираю следующий трек…');
  assert.equal(player.run("effects.at(-1).options.fill"),'forwards');
  player.run('releaseNext([tracks[2]])');
  await loading;
  player.run('fit()');
  assert.equal(player.run('cur.videoId'),'c');
  assert.equal(player.run('effects.at(-2).cancelled'),true,'A resolved pick releases the waiting effect');
  assert.notEqual(player.dom.get('buffer').textContent,'Выбираю следующий трек…');
  player.run("altx(); window.matchMedia=()=>({matches:true}); q=[tracks[3]]; altx(); fit()");
  assert.equal(player.run('effects.length'),4,'Reduced motion skips both effects');
  assert.equal(player.run('cur.videoId'),'d');
}
async function testSkipBurstReadyReserve(){
  const player=gestureHarness(); await player.run('play()'); await settle();
  player.run(`
    q=[]; dwell=0;
    var roomy=Array.from({length:10},(_,i)=>({...tracks[1],videoId:'reserve-'+i,queue_id:-i-10,
      audio_url:'/audio/reserve-'+i}));
    var burstReply=false, holdRefill=false;
    api=async (url,body)=>{
      calls.push({url,body});
      if(!url.startsWith('/api/next')) return {};
      if(holdRefill) return new Promise(()=>{});
      const burst=burstReply&&!url.includes('settled=1');
      return {tracks:[],exploration:burst?roomy.slice(2):roomy.slice(0,4),
        skip_burst:burst?3:0,discovery_reserve:burst?8:4,single_next:true,
        selection_trust:70,selection_metrics:{}};
    };
  `);
  await player.run('refill()');
  assert.equal(player.run('exploration.length'),4);
  assert.equal(player.run('visibleQueue()[0].videoId'),'reserve-0');
  player.run('burstReply=true');
  await player.run('refill()');
  assert.equal(player.run('exploration.length'),8);
  assert.equal(player.run('visibleQueue()[0].videoId'),'reserve-0','A new batch keeps the announced track');
  player.tick(500); player.run("X.audio.currentTime=.5; X.seek(40); calls=[]; updateTransport()");
  assert.equal(player.run('calls.length'),0,'Seeking does not count as sustained listening');
  player.tick(2500); player.run("X.audio.currentTime=42.5; updateTransport()");
  await player.run('refillPending');
  assert.equal(player.run('selection.skip_burst'),0);
  assert.equal(player.run('exploration.length'),4);
  assert.equal(player.run('visibleQueue()[0].videoId'),'reserve-0');
  await player.run("nextTrack('early')"); await settle();
  await player.run('refill()');
  player.run('holdRefill=true');
  for(let i=0;i<6;i++){
    assert.equal(player.run(`
      var next=visibleQueue()[0], cached=B.local.files.get(next.videoId);
      altx();
      cur.videoId===next.videoId&&X.audio===cached&&!X.audio.paused
    `),true,'Rapid browsing plays the preloaded element before refill returns');
    player.tick(210); await settle();
  }
  assert.equal(player.run('visibleQueue().length'),1);
}
async function testOptimisticGestures(){
  const rollback=gestureHarness(); await rollback.start();
  rollback.run('var previousAudio=X.audio; altx()');
  assert.equal(rollback.run('cur.videoId'),'b','First Alt+X switches immediately');
  assert.equal(rollback.run('X.audio.paused'),false,'Next file plays immediately');
  assert.equal(rollback.run("B.local.files.get('a')===previousAudio"),true,'Old Audio stays pinned');
  assert.equal(rollback.events().length,0,'Tentative old skip and preview start are deferred');
  rollback.tick(100); rollback.run('altx()');
  assert.equal(rollback.run('cur.videoId'),'a');
  assert.equal(rollback.run('X.audio===previousAudio'),true);
  assert.equal(rollback.run('X.pos()'),44,'Target uses first-press position and remaining duration');
  assert.equal(rollback.run('dwell'),3);
  assert.equal(rollback.run('halfskip'),true);
  assert.equal(rollback.run('lastPos'),null,'Seek jump cannot inflate listening time');
  assert.equal(rollback.run("picked.has('q-b')"),false,'Canceled preview remains eligible');
  assert.equal(rollback.run('q[0].videoId'),'b','Rollback restores the queue');
  rollback.run("B.local.files.get('b').listeners.playing()");
  rollback.run('previousAudio.listeners.ended()');
  assert.equal(rollback.run('cur.videoId'),'a','Queued old ended after rollback cannot end a track that was just seeked');
  rollback.tick(300); await settle();
  assert.equal(rollback.events().length,0,'Canceled preview creates no learning or platform event');
  assert.equal(rollback.dom.get('title').textContent,'Song a');

  const committed=gestureHarness(); await committed.start();
  committed.run('altx()'); committed.tick(199);
  assert.equal(committed.events().length,0);
  committed.tick(1);
  assert.deepEqual(committed.events().map(e=>[e.kind,e.videoId]),[['early','a']],'First event posts immediately; preview start waits for its receipt');
  await committed.run('eventDelivery');
  assert.deepEqual(committed.events().map(e=>[e.kind,e.videoId]),[['early','a'],['start','b']]);
  assert.equal(committed.events()[0].pos,20);
  assert.equal(committed.events()[0].dwell,3);
  assert.equal(committed.events()[0].queue_size,3);
  assert.equal(committed.events()[0].manual_switch,true);
  assert.equal(committed.events()[1].manual_switch,false);
  assert.equal(committed.events()[1].queue_size,2);
  assert.equal(committed.run("calls.some(x=>x.url==='/api/rate')"),false,'Next is not a permanent dislike');
  committed.tick(200);
  assert.equal(committed.events().length,2,'Commit sends each event once');
  assert.equal(committed.events().filter(e=>e.manual_switch).length,1,'One confirmed manual switch emits exactly one growth event');

  const liked=gestureHarness(); await liked.start();
  liked.run('altx(); like()');
  await liked.run('eventDelivery');
  assert.deepEqual(liked.events().map(e=>[e.kind,e.videoId]),[['early','a'],['start','b'],['like','b']]);
  assert.equal(liked.run("calls.find(x=>x.url==='/api/rate').body.rating"),'LIKE');

  const endedPreview=gestureHarness(); await endedPreview.start();
  endedPreview.run("altx(); X.audio.currentTime=100; X.audio.listeners.ended()");
  assert.equal(endedPreview.run('cur.videoId'),'c');
  await endedPreview.run('eventDelivery');
  const afterEnd=endedPreview.events();
  assert.deepEqual(afterEnd.slice(0,3).map(e=>[e.kind,e.videoId]),[['early','a'],['start','b'],['end','b']]);
  endedPreview.tick(200);
  assert.equal(endedPreview.run('cur.videoId'),'c','Old decision timer cannot switch another track');
  assert.equal(endedPreview.events().length,afterEnd.length);

  const delayed=gestureHarness(); await delayed.start();
  delayed.run(`
    q=[]; var releaseNext;
    api=(url,body)=>{ calls.push({url,body}); return new Promise(resolve=>{releaseNext=resolve}) };
  `);
  const pendingPlay=delayed.run('altx()');
  delayed.tick(100); delayed.run('altx()');
  delayed.run('releaseNext([tracks[1]])');
  await pendingPlay; await settle();
  assert.equal(delayed.run('cur.videoId'),'a','Late next response cannot replace restored track');
  assert.equal(delayed.run('X.pos()'),20,'Nothing was prepared, so the track never stopped and does not jump (issue #100)');
  assert.equal(delayed.run('X.audio.paused'),false);
  assert.equal(delayed.events().length,0);
  delayed.run('cur=null; altx(); altx()');

  const empty=gestureHarness(); await empty.start();
  await empty.run('q=[]; altx()');
  assert.equal(empty.run('cur.videoId'),'a','With no track ready the skipped track plays on (issue #100)');
  assert.equal(empty.dom.get('status').textContent,'Следующий трек ещё не готов');
  empty.run('altx()');
  assert.equal(empty.run('cur.videoId'),'a','Double restores old audio even while queue is empty');
  assert.equal(empty.run('X.pos()'),20,'and it goes on where it was');
  assert.equal(empty.run('X.audio.paused'),false);
  empty.tick(300);
  assert.equal(empty.events().length,0);

  const oldEnded=gestureHarness(); await oldEnded.start();
  oldEnded.run(`
    q=[]; var releaseNext;
    api=(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/next') ?
      new Promise(resolve=>{releaseNext=resolve}) : Promise.resolve({}) };
  `);
  const loadingNext=oldEnded.run('altx()');
  // The old track plays on (issue #100) and runs out: a browser fires 'pause' and then 'ended'.
  oldEnded.run(`var oldAudio=altxGesture.snapshot.audio; oldAudio.currentTime=100; oldAudio.paused=true;
    oldAudio.listeners.pause(); oldAudio.listeners.ended()`);
  assert.equal(oldEnded.events().length,0,'Queued old ended must not commit the tentative transition');
  assert.equal(oldEnded.run('altxGesture!==null'),true);
  oldEnded.tick(200); oldEnded.run('releaseNext([tracks[1]])');
  await loadingNext; await settle();
  await oldEnded.run('eventDelivery');
  assert.deepEqual(oldEnded.events().map(e=>[e.kind,e.videoId]),[['early','a'],['start','b']]);

  const aborted=gestureHarness(); await aborted.start();
  aborted.run(`
    var rejectPreview;
    B.local.files.get('b').play=function(){ this.paused=false;
      return new Promise((_,reject)=>{rejectPreview=reject}) };
    altx(); altx();
  `);
  const restoredStatus=aborted.dom.get('status').textContent;
  aborted.run("rejectPreview(Object.assign(new Error('paused preview'),{name:'AbortError'}))");
  await settle();
  assert.equal(aborted.dom.get('status').textContent,restoredStatus,'Expected preview abort cannot overwrite restored-player status');
  assert.equal(aborted.run('cur.videoId'),'a');
  assert.equal(aborted.run('X.audio.paused'),false);
  aborted.run("X.audio.play=()=>Promise.reject(Object.assign(new Error('autoplay'),{name:'NotAllowedError'})); X.play()");
  await settle();
  assert.equal(aborted.dom.get('startbtn').hidden,false,'An actual current playback failure offers a direct gesture');
  assert.equal(aborted.dom.get('status').textContent,'Браузеру нужно разрешение на звук');
}

async function testPlayOnOpen(){
  const fresh=gestureHarness();
  fresh.run("q=[]; poll=()=>{}; api=async(url,body)=>{calls.push({url,body}); return url.startsWith('/api/next') ? tracks : {}}");
  fresh.fire('DOMContentLoaded');
  await settle();
  assert.equal(fresh.run('cur.videoId'),'a');
  assert.equal(fresh.run('X.audio.paused'),false,'Opening the page plays the first prepared track without a command');
  assert.equal(fresh.dom.get('startbtn').hidden,true);
  fresh.fire('pagehide');
  assert.equal(fresh.beacons().length,0,'A playing event without media progress is not heard audio');
  fresh.tick(120); fresh.run('X.audio.currentTime=.12; X.audio.listeners.timeupdate()');
  fresh.fire('pagehide');
  assert.equal(fresh.beacons().length,1,'Closing after actual media progress preserves the heard interval');

  const blocked=gestureHarness();
  blocked.run(`
    poll=()=>{};
    var allowedPlay=Audio.prototype.play;
    Audio.prototype.play=()=>Promise.reject(Object.assign(new Error(),{name:'NotAllowedError'}));
  `);
  blocked.fire('DOMContentLoaded');
  await settle();
  assert.equal(blocked.dom.get('startbtn').hidden,false);
  assert.equal(blocked.events().length,0);
  blocked.fire('pagehide');
  assert.equal(blocked.beacons().length,0,'Closing a blocked page must not train skip feedback');
  blocked.tick(6000);
  assert.equal(blocked.dom.get('status').textContent,'Браузеру нужно разрешение на звук');
  blocked.run("Audio.prototype.play=allowedPlay; $('startbtn').onclick()");
  await settle();
  assert.equal(blocked.run('X.audio.paused'),false);
  assert.equal(blocked.dom.get('startbtn').hidden,true);
  assert.deepEqual(blocked.events().map(e=>[e.kind,e.videoId]),[['start','a']]);

  const output=gestureHarness();
  output.run("poll=()=>{}; Audio.prototype.play=()=>Promise.reject(new Error('Audio device unavailable'))");
  output.fire('DOMContentLoaded'); await settle(); output.tick(6000);
  assert.equal(output.dom.get('status').textContent,'Не удалось запустить звук','An output failure is not a permission diagnosis');
  assert.equal(output.dom.get('startbtn').hidden,false);
  assert.equal(output.run('cur.videoId'),'a');
  assert.equal(output.events().length,0,'A failed output cannot fabricate listening or consume another track');
}

async function testStaleYieldAndResume(){
  const page=gestureHarness(); await page.start();
  page.run(`
    var owner=PID, releaseOwner=null;
    api=async(url,body)=>{
      calls.push({url,body});
      if(url==='/api/alive') return releaseOwner===false ?
        new Promise(resolve=>{releaseOwner=resolve}) : {active:owner};
      return [];
    };
  `);
  await page.run('yieldToActivePage()');
  assert.equal(page.run('X.audio.paused'),false,'Discard a delayed yield after ownership returns');
  page.run("owner='other'; releaseOwner=false");
  const delayed=page.run('yieldToActivePage()'); await settle();
  await page.run("nextTrack('end')");
  page.run("releaseOwner({active:owner}); releaseOwner=null");
  await delayed; await settle();
  assert.equal(page.run('X.audio.paused'),false,'A handoff reply cannot pause a newer playback attempt');
  await page.run('yieldToActivePage()');
  assert.equal(page.run('X.audio.paused&&!started'),true);
  assert.equal(page.dom.get('startbtn').hidden,false);
  page.run('calls=[]; like()'); await settle();
  assert.equal(page.run('started&&!X.audio.paused'),true);
  assert.deepEqual(page.events().map(e=>e.kind),['start']);
  assert.equal(page.run("calls.some(c=>c.url==='/api/rate')"),false);
  page.run('calls=[]; X.audio.pause(); like()'); await settle();
  assert.equal(page.run('X.audio.paused'),false,'Paused audio resumes even before the native pause event arrives');
  assert.deepEqual(page.events().map(e=>e.kind),['start']);
  assert.equal(page.run("calls.some(c=>c.url==='/api/rate')"),false);
}

async function testAudibleReaction(){
  const page=gestureHarness();
  await page.run('play()'); await settle();
  page.tick(127); page.run("X.audio.currentTime=.127; X.audio.listeners.waiting()");
  page.tick(700); page.run("X.audio.listeners.playing()");
  page.tick(42); page.run("X.audio.currentTime=.169; X.audio.muted=true; X.audio.listeners.volumechange()");
  page.tick(400); page.run("X.audio.currentTime=.569; X.audio.muted=false; X.audio.listeners.volumechange()");
  page.tick(11); page.run("X.audio.currentTime=.580; X.seek(22); X.pause()");
  page.tick(300); page.run("X.play()");
  page.tick(93); page.run("X.audio.currentTime=22.093; altx()");
  assert.equal(page.run('altxGesture.oldEvent.reaction_ms'),273);
  page.tick(200); await page.run('eventDelivery');
  assert.equal(page.events().find(e=>e.kind==='early').reaction_ms,273,'The double-press window adds no listening time');

  const undo=gestureHarness();
  await undo.run('play()'); await settle(); undo.run('calls=[]');
  undo.tick(79); undo.run("X.audio.currentTime=.079; altx()");
  undo.tick(120); undo.run("X.audio.currentTime=.120; altx()");
  undo.tick(33); undo.run("X.audio.currentTime+=.033; altx()");
  undo.tick(200); await undo.run('eventDelivery');
  const skips=undo.events().filter(e=>e.kind==='early');
  assert.equal(skips.length,1);
  assert.equal(skips[0].reaction_ms,112,'Undo restores the original clock across the seek and excludes preview time');

  const blocked=gestureHarness();
  blocked.run('Audio.prototype.play=()=>Promise.resolve()');
  await blocked.run('play()'); blocked.tick(1500); blocked.run('altx()');
  assert.equal(blocked.run('altxGesture.oldEvent.reaction_ms'),undefined,'No sound onset provides no reaction sample');
}

// #506 (the owner, 2027-01-01: every millisecond matters): a skip is measured up to the key press. The skip command
// reached the page 1.2 s after the press, so the last 1.2 s of listening leave the heard time, the played ranges, the
// reaction and the position; a press without a stamp, or with a stamp from a clock that moved, is taken as it comes.
async function testSkipIsMeasuredUpToTheKeyPress(){
  const page=gestureHarness();
  page.run('Date.now=()=>1e12+performance.now()');
  await page.run('play()'); await settle();
  page.tick(100); page.run("X.audio.currentTime=.1; X.audio.listeners.timeupdate()");
  page.tick(5000); page.run("X.audio.currentTime=5.1; X.audio.listeners.timeupdate()");
  const full=JSON.parse(page.run("JSON.stringify(eventData('early',true))"));
  page.run("altx({at:Date.now()-1200,got:Date.now()-5})");
  const event=page.run('altxGesture.oldEvent');
  assert.equal(event.press_late_ms,1200);
  assert(Math.abs(event.dwell-(full.dwell-1.2))<.002,'The heard time ends at the press: '+event.dwell+' vs '+full.dwell);
  assert.equal(event.reaction_ms,full.reaction_ms-1200,'The reaction ends at the press');
  assert(Math.abs(event.pos-(5.1-1.2))<1e-9,'The position is where the track was at the press');
  const end=ranges=>ranges.at(-1)?.[1];
  assert(Math.abs(end(event.played)-(end(full.played)-1.2))<.002,'The played ranges end at the press');
  page.tick(200); await page.run('eventDelivery');
  assert.equal(page.events().find(e=>e.kind==='early').press_late_ms,1200,'The worker gets the measure up to the press');

  // The track stalled right after the press: nothing sounded after it, so nothing heard before it is cut.
  const stalled=gestureHarness();
  stalled.run('Date.now=()=>1e12+performance.now()');
  await stalled.run('play()'); await settle();
  stalled.tick(100); stalled.run("X.audio.currentTime=.1; X.audio.listeners.timeupdate()");
  stalled.tick(5000); stalled.run("X.audio.currentTime=5.1; X.audio.listeners.timeupdate()");
  stalled.tick(200); stalled.run("X.audio.currentTime=5.3; X.audio.listeners.waiting()");
  const heard=JSON.parse(stalled.run("JSON.stringify(eventData('early',true))"));
  stalled.tick(1000); stalled.run("altx({at:Date.now()-1200,got:Date.now()-5})");   // pressed 0.2 s before the stall
  const kept=stalled.run('altxGesture.oldEvent');
  assert.equal(kept.press_late_ms,1200);
  assert(Math.abs(kept.dwell-(heard.dwell-.2))<.002,'Only the 0.2 s that sounded after the press leave: '+kept.dwell+' vs '+heard.dwell);
  assert(Math.abs(kept.pos-5.1)<.002,'The position at the press: '+kept.pos);
  assert(Math.abs(kept.reaction_ms-(heard.reaction_ms-200))<=2,'The reaction loses only what sounded after the press');

  // Pressed before the track sounded, on a clock that moves between readings: nothing was heard at the press, so no
  // range, no heard time and no reaction sample are left (a real skip would else be scored on a rounding remainder).
  for(let run=0;run<10;run++){
    const early=gestureHarness();
    early.run('Date.now=()=>1e12+performance.now()');
    await early.run('play()'); await settle();
    early.tick(700); early.run("X.audio.currentTime=.75");   // ahead of the clock: the running stretch is measured by the clock
    early.run("var realNow=performance.now, drift=0; performance.now=()=>realNow()+(drift+=.002)");
    early.run("altx({at:Date.now()-2000,got:Date.now()-5})");
    const none=early.run('altxGesture.oldEvent');
    assert.deepEqual(JSON.parse(JSON.stringify(none.played)),[],'No range is left of a track heard wholly after the press');
    assert.equal(none.dwell,0);
    assert.equal(none.reaction_ms,undefined,'A press before any sound gives no reaction sample');
  }
  // Late by 8 s on a page whose timeupdate checkpoints every 250 ms: all 8 s are cut, not only the last few spans.
  const steady=gestureHarness();
  steady.run('Date.now=()=>1e12+performance.now()');
  await steady.run('play()'); await settle();
  for(let step=1;step<=80;step++){ steady.tick(250); steady.run(`X.audio.currentTime=${step*.25}; X.audio.listeners.timeupdate()`) }
  const whole20=JSON.parse(steady.run("JSON.stringify(eventData('early',true))"));
  steady.run("altx({at:Date.now()-8000,got:Date.now()-5})");
  assert(Math.abs(steady.run('altxGesture.oldEvent.dwell')-(whole20.dwell-8))<.01,'An 8 s late press cuts 8 s: '+steady.run('altxGesture.oldEvent.dwell'));

  for(const press of ['{}','{at:Date.now()-60000,got:Date.now()}','{at:Date.now()+500,got:Date.now()}']){
    const plain=gestureHarness();
    plain.run('Date.now=()=>1e12+performance.now()');
    await plain.run('play()'); await settle();
    plain.tick(100); plain.run("X.audio.currentTime=.1; X.audio.listeners.timeupdate()");
    plain.tick(5000); plain.run("X.audio.currentTime=5.1; X.audio.listeners.timeupdate()");
    const whole=JSON.parse(plain.run("JSON.stringify(eventData('early',true))"));
    plain.run(`altx(${press})`);
    const taken=plain.run('altxGesture.oldEvent');
    assert.equal(taken.press_late_ms,undefined,press);
    assert.equal(taken.dwell,whole.dwell,press);
    assert.equal(taken.reaction_ms,whole.reaction_ms,press);
  }
}

async function testGuestPlayback(){
  assert.equal(gestureHarness('?name=guest').run('GUEST'),false);
  async function openGuest(size){
    const page=gestureHarness('?guest');
    page.run(`
      q=[]; calls=[];
      var guestRows=Array.from({length:${size}},(_,i)=>({videoId:'id'+i,title:'Song '+i,
        artists:'Artist '+i,platform:'youtube',audio_url:'/audio/'+i,mood:'calm'}));
      api=(url,body)=>{
        calls.push({url,body});
        if(url==='/api/guest') return Promise.resolve({tracks:guestRows});
        if(url.startsWith('/api/cmd?')) return new Promise(()=>{});
        if(url==='/api/guest-active') return Promise.resolve({});
        throw Error('Unexpected guest request '+url);
      };
      applyMode();
    `);
    page.fire('DOMContentLoaded'); await settle(); await settle();
    return page;
  }
  const page=await openGuest(11);
  assert.equal(page.run('GUEST&&!X.audio.paused&&q.length===0'),true);
  assert.equal(page.dom.get('dev').hidden,true);
  const heard=[];
  for(let i=0;i<11;i++){
    heard.push(page.run('cur.videoId'));
    const next=page.run('visibleQueue()[0].videoId');
    assert(page.run('B.local.files.size<=6'));
    page.run("var cachedGuest=B.local.files.get(visibleQueue()[0].videoId); nextTrack('end')");
    assert.equal(page.run('cur.videoId'),next);
    assert.equal(page.run('X.audio===cachedGuest&&!X.audio.paused'),true);
    await settle();
  }
  assert.equal(new Set(heard).size,11,'Use the catalog before replaying');
  assert.notEqual(page.run('cur.videoId'),heard.at(-1),'A new round avoids immediate repeats');
  await page.run('eventDelivery');
  page.run("like(); $('dev').open=true; savedRefresh(); refreshResources(); refreshJevUsage()");
  assert.equal(page.run('moodReactions.at(-1).weight'),1);
  page.run('altx()'); page.fire('pagehide');
  assert.deepEqual(page.beaconUrls(),['/api/bye']);
  assert.equal(page.run("calls.filter(c=>c.url==='/api/guest').length"),1);
  assert.equal(page.run("calls.every(c=>c.url==='/api/guest'||c.url.startsWith('/api/cmd?')||(c.url==='/api/guest-active'&&Object.keys(c.body).join(',')==='pid'))"),true);

  const one=await openGuest(1);
  one.run("var firstGuest=cur.queue_id; nextTrack('end')");
  assert.equal(one.run("cur.videoId==='id0'&&cur.queue_id!==firstGuest&&!X.audio.paused"),true);
  one.run('X.audio.listeners.error()'); await settle();
  one.tick(3000); await settle();
  assert.equal(one.run('cur==null&&guestFailed.has("id0")'),true);
  assert.equal(one.run("calls.filter(c=>c.url==='/api/guest').length"),1,'A failed sole file cannot trigger a request loop');
}

async function testCommittedFIFO(){
  const fifo=gestureHarness(); await fifo.start();
  fifo.run(`
    for(let i=4;i<33;i++) tracks.push({queue_id:'q-extra-'+i,videoId:'extra-'+i,title:'Extra '+i,
      artists:'Artist',audio_url:'/audio/extra-'+i});
    var serverQueue=tracks.slice(1), target=32;
    api=async(url,body)=>{
      calls.push({url,body});
      if(url.startsWith('/api/next')) return [...serverQueue];
      if(url.startsWith('/api/stats')) return {counts:{pool:25,liked:0,disliked:0},sources:[],queue_target:target,queued:serverQueue.length};
      if(url.startsWith('/api/track')) return {};
      if(url==='/api/event'&&body.kind==='start') serverQueue=serverQueue.filter(t=>t.queue_id!==body.queue_id);
      return {};
    };
  `);
  const expected=JSON.parse(fifo.run('JSON.stringify(tracks.slice(1).map(queueKey))'));
  await fifo.run('refill()'); await fifo.run('savedRefresh()');
  assert.deepEqual(JSON.parse(fifo.run('JSON.stringify(q.map(queueKey))')),expected,'Growth appends to the existing FIFO');
  assert.equal(fifo.run('q.length'),32,'Server-owned queue has no client-side hard cap');
  assert.equal(fifo.run('B.local.files.size'),6,'Only current and five next files are browser-preloaded');
  assert.equal(fifo.dom.get('bet-bars').children.length,33,'Current plus every waiting member is in the primary graph');
  assert.equal(fifo.run('chartNodes.size'),33);
  assert(!html.includes('id="queue-tail"'));
  assert(!html.includes('id="queue-more"'));
  assert(fifo.dom.get('bet-bars').textContent.includes('Extra 32'));

  fifo.run('like()'); await fifo.run('refill()');
  assert.deepEqual(JSON.parse(fifo.run('JSON.stringify(q.map(queueKey))')),expected,'A like cannot replace or clear queued entries');
  fifo.run('target=2'); await fifo.run('refill()'); await fifo.run('savedRefresh()');
  assert.deepEqual(JSON.parse(fifo.run('JSON.stringify(q.map(queueKey))')),expected,'A smaller target drains without truncation');
  assert.equal(fifo.dom.get('buffer').textContent,'В очереди: 32');

  await fifo.run("nextTrack('end')"); await fifo.run('eventDelivery'); await settle();
  assert.equal(fifo.run('cur.queue_id'),expected[0]);
  await fifo.run("nextTrack('early')"); await fifo.run('eventDelivery'); await settle();
  assert.equal(fifo.run('cur.queue_id'),expected[1]);
  while(fifo.run('q.length')){ await fifo.run("nextTrack('end')"); await fifo.run('eventDelivery'); await settle() }
  assert.deepEqual(fifo.events().filter(e=>e.kind==='start').map(e=>e.queue_id),expected,'Every committed entry airs once, in FIFO order');
  assert.equal(fifo.run('serverQueue.length'),0);
  assert.equal(fifo.run("calls.some(x=>x.url.includes('branch='))"),false);
  assert.equal(fifo.run("calls.filter(x=>x.url.startsWith('/api/next')).every(x=>x.url.startsWith('/api/next?view=1'))"),true,'Client fetches the complete canonical queue and its trust depth');

  const restored=gestureHarness(); await restored.start();
  restored.run('altx()'); await settle();
  restored.run(`
    var tail=[{queue_id:'q-e',videoId:'e',title:'Song e',audio_url:'/audio/e'},
      {queue_id:'q-f',videoId:'f',title:'Song f',audio_url:'/audio/f'}];
    api=async(url,body)=>{ calls.push({url,body}); return [...tracks.slice(1),...tail] };
  `);
  await restored.run('refill()');
  assert.deepEqual(JSON.parse(restored.run('JSON.stringify(q.map(queueKey))')),['q-c','q-d','q-e','q-f']);
  restored.run('altx()');
  assert.deepEqual(JSON.parse(restored.run('JSON.stringify(q.map(queueKey))')),['q-b','q-c','q-d','q-e','q-f'],'Rollback puts preview back at the original head and retains the appended tail');
  assert.equal(restored.events().length,0);

  const failedHead=gestureHarness(); await failedHead.start();
  failedHead.run("B.local.files.get('b').play=function(){this.listeners.error(); return Promise.resolve()}; nextTrack('end')");
  assert.equal(failedHead.run('cur.videoId'),'c');
  await failedHead.run('eventDelivery');
  assert(failedHead.dom.get('notice').textContent.includes('Song b'));
  assert(failedHead.events().some(e=>e.kind==='unplayable:Local file'&&e.queue_id==='q-b'));
}

// M73 (The owner 2026-12-08): the normal window (no ?dev) shows how the player picks, from data the backend already returns.
// #538 (the owner, 2027-01-01): in Russian, and about how the picks probe the listener by sound and hold time.
async function testAlgorithmPanel(){
  assert(html.includes('id="algo-panel"'),'The panel is part of the player window markup');
  // #382: in the docked playlist the panel fills the room under the current track's cover, and gives it up to the
  // track's media screens.
  assert(html.includes('#player-shell[data-layout="list"]:has(#track-current[data-screens]) #algo-panel{display:none}'),'The docked playlist gives the media screens the panel\'s room');
  const page=gestureHarness(); await page.start();
  page.run(`
    var statsReplies=[];
    api=async(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/stats')?statsReplies.shift():[] };
    cur={queue_id:'q-now',videoId:'sp:now',title:'Midnight City',artists:'M83',platform:'spotify',bet_score:.24,keep_chance:.12,
      bet_contributions:{experience:.18,game:-.07,similarity:.11,novelty:0},why_pick:'по источникам +0.30: новый источник',
      sound_near:{held:.4,left:.3},
      sources:[{platform:'spotify',kind:'playlist',key:'x',title:'Spotify: плейлист Night drive'}]};
    exploration=[{videoId:'o1',title:'Near',keep_chance:.3,sound_near:{held:.5}},{videoId:'o2',title:'Far',keep_chance:.1},
      {queue_id:'q-played',videoId:'o3',title:'Played already',keep_chance:.9},{videoId:'sp:now',title:'On show',keep_chance:.9}];
    picked.add('q-played');
    moodReactions.length=0;
    moodReactions.push({track:{queue_id:'q-held',videoId:'held',title:'Held long'},weight:.4,ms:2450,at:Date.now()-1,kind:'early'},
                       {track:{queue_id:'q-left',videoId:'left',title:'Left fast'},weight:-.6,ms:420,at:Date.now(),kind:'early'});
    previewNext={anchor:'q-now',videoId:'o1'};
    selection={selection_trust:62,selection_depth:3,single_next:true,exploration:[{},{}],skip_burst:0,
      selection_metrics:{catalog_size:59101,listened_percent:58.3,bet_accuracy_percent:71.2,bet_count:42}};
    blocks['algo-panel'].reset(); renderAlgoPanel();
  `);
  const text=id=>page.dom.get(id).innerHTML;
  assert.equal(page.dom.get('algo-panel').hidden,false,'Shown without ?dev');
  const summary=page.dom.get('algo-summary').textContent;
  assert(summary.includes('Уверенный подбор · на 3 трека вперёд · наготове 2 варианта · доверие 62 из 100'),summary);
  assert(summary.includes('в каталоге 59 тыс.')&&summary.includes('слушаешь в среднем 58% трека'),summary);
  assert(!/[A-Za-z]{4,}/.test(summary),'The summary is in Russian: '+summary);
  assert(!summary.includes('accurate')&&!summary.includes('71%'),'The bet "accuracy" that every bet scored high on is gone');
  const now=text('algo-current');
  assert(now.includes('Шанс дослушать 12%'),'The chance to keep it, as on the timeline');
  // Which recent play it sounds like, the strongest pull first (weight × likeness: .4×.4 over −.6×.3).
  assert(now.indexOf('Звучит как «Left fast», пропущенный за <span data-live>420 мс</span>')>0,now);
  assert(now.indexOf('Звучит как «Held long», который звучал <span data-live>2,4 с</span>')>now.indexOf('Left fast'),now);
  const order=['experience','similarity','game'].map(k=>now.indexOf('data-signal="'+k+'"'));
  assert(order.every(i=>i>=0)&&order[0]<order[1]&&order[1]<order[2],'Signals ordered by strength');
  assert(!now.includes('data-signal="novelty"'),'A zero signal is not listed');
  assert(now.includes('Долгий опыт')&&now.includes('+9.0')&&now.includes('−3.5'),'Contributions in points of 100');
  assert(now.includes('Расчёт: по источникам +0.30'),'The worker\'s own reason');
  assert(now.includes('Откуда: Spotify · плейлист Night drive'),'Where the track came from: '+now);
  // What the page saw at the key shows at once, before the first stats read and before the worker has recorded it.
  assert(text('algo-recent').includes('Left fast')&&text('algo-recent').includes('Held long'),text('algo-recent'));
  const sound=text('algo-sound');
  assert(sound.includes('Звучание известно у 1 из 2 вариантов'),sound);
  assert(sound.includes('<span data-live>Тянет к «Held long» · 2,4 с</span>')&&!sound.includes('звук не измерен'),'Both sounds are known: the track on show carries its likeness to the skipped one: '+sound);
  assert(sound.includes('<span data-live>Уводит от «Left fast» · 420 мс</span>'),sound);
  assert(sound.indexOf('Left fast')<sound.indexOf('Held long'),'Newest first');
  assert(sound.indexOf('▸ Near')>0&&sound.indexOf('▸ Near')<sound.indexOf('Far'),'Options ranked by the page\'s own score, its choice marked: '+sound);
  assert(sound.includes('30%'),'Each option\'s chance');
  assert(!sound.includes('Played already')&&!sound.includes('On show'),'Only options the page can still choose: '+sound);
  page.run("previewNext={anchor:'q-earlier',videoId:'o1'}; renderAlgoPanel()");
  assert(!text('algo-sound').includes('▸'),'A choice made for another track is not marked');
  page.run("previewNext={anchor:'q-now',videoId:'o1'}; renderAlgoPanel()");

  // Stats: read on a track change, once more after the server cache expires, then every 15 s; a bad reply keeps the old.
  page.run(`var clockNow=1e6; Date.now=()=>clockNow;
    statsReplies=[{health:{state:'struggling',recent:-.4,before:-.3,fast_skips:.7},counts:{pool:540,liked:3,disliked:1},sound:{measured:23104},
      finish_rate:{session:{done:3,plays:40},day:{done:6,plays:100},week:{done:90,plays:1000}},
      bet_history:[{title:'Old',bet_score:.8,reward:-.9}],
      listening:[{queue_id:'q-held',videoId:'held',title:'Held long',outcome:'early',dwell_s:2.4,length_s:200,reaction_ms:2450,reward:-.5},
        {queue_id:'q-done',videoId:'done',title:'Whole',outcome:'done',dwell_s:200,length_s:200,reward:1},
        {queue_id:'q-none',videoId:'none',title:'Silent',outcome:'unheard',dwell_s:0,length_s:180,reward:null},
        {queue_id:'q-old',videoId:'old',title:'Older skip',outcome:'alt_x',dwell_s:1.1,length_s:180,reaction_ms:1100,reward:-.8}],
      sources:[]}];`);
  const statsCalls=()=>page.run("calls.filter(c=>c.url.startsWith('/api/stats')).length");
  await page.run('refreshAlgoStats()');
  assert.equal(statsCalls(),1);
  assert(page.dom.get('algo-summary').textContent.includes('⚠ пропуски пока не улучшают подбор · быстрых пропусков 70%'));
  assert.equal(page.dom.get('algo-summary').dataset.health,'struggling');
  // #566: the finish rate, the player's main measure, leads the panel.
  assert(page.dom.get('algo-summary').textContent.startsWith('Дослушано в этой сессии 3 из 40 (8%) · за сутки 6% · за неделю 9% · ⚠ пропуски'),
    page.dom.get('algo-summary').textContent);
  const recent=text('algo-recent');
  assert(recent.indexOf('Left fast')<recent.indexOf('Held long')&&recent.indexOf('Held long')<recent.indexOf('Whole'),'Newest first, the unrecorded skip on top: '+recent);
  assert.equal((recent.match(/Held long/g)||[]).length,2,'A recorded play is not listed twice (the title attribute and the cell)');
  // What only the page measured is marked live: the picture tests leave it out, as it differs by milliseconds per run.
  assert(/Left fast<\/td><td class="algo-miss" data-live>420 мс<\/td><td class="algo-miss" data-live>▼ 60<\/td>/.test(recent),recent);
  assert(/Held long<\/td><td class="algo-hit">2,4 с<\/td><td class="algo-hit">▲ 40<\/td>/.test(recent),'The page\'s pull, not the worker\'s score, where the page has it: '+recent);
  assert(/Whole<\/td><td class="algo-hit">целиком<\/td><td class="algo-hit">▲ 100<\/td>/.test(recent),recent);
  assert(/Silent<\/td><td class="algo-miss">не звучал<\/td><td>·<\/td>/.test(recent),recent);
  assert(/Older skip<\/td><td class="algo-miss">1,1 с<\/td><td class="algo-miss">▼ 80<\/td>/.test(recent),recent);
  assert(recent.includes('Обычно пропускаешь через 1,7 с · дослушано 1 из 5'),'The usual skip is the median hold of the recorded skips: '+recent);
  assert(recent.includes('Шанс дослушать сейчас в среднем 17%'),'The chance on show beside what was really kept: '+recent);
  assert(text('algo-sound').includes('Подбор знает звучание 23 тыс. треков'));
  await page.run('refreshAlgoStats()');
  assert.equal(statsCalls(),1,'Same track, too soon: no new read');
  page.run('clockNow+=6000; statsReplies=[[]]'); await page.run('refreshAlgoStats()');
  assert.equal(statsCalls(),2,'One more read once the server cache has expired');
  assert(text('algo-recent').includes('Whole'),'A malformed reply keeps the last numbers');
  page.run('clockNow+=6000'); await page.run('refreshAlgoStats()');
  assert.equal(statsCalls(),2);
  page.run('clockNow+=15000; statsReplies=[{bet_history:[],listening:[],sources:[]}]'); await page.run('refreshAlgoStats()');
  assert.equal(statsCalls(),3,'Periodic read');
  page.run("cur={...cur,queue_id:'q-next',videoId:'next',bet_score:undefined,keep_chance:undefined,sound_near:undefined,bet_contributions:undefined,bet_components:undefined}; statsReplies=[{bet_history:[],sources:[]}]");
  await page.run('refreshAlgoStats()');
  assert.equal(statsCalls(),4,'A new track reads at once');
  assert(text('algo-current').includes('Пробный трек, без ставки'));
  assert(text('algo-current').includes('Звучание этого трека не измерено'));
  page.run('started=true; X.audio.paused=false; like()');
  assert(page.run("blocks['algo-panel'].state().recheckAt")>0,'A like asks for a fresh read');
  assert.equal(page.run('selection.selection_trust'),62,'The panel only reads: the selection is untouched');
  // #423: every play the worker sends (at most 15); the window keeps the rows that fit. A worker older than #538 sends
  // no listening: the rated plays stand in, with their score as the pull.
  page.run(`moodReactions.length=0; blocks['algo-panel']=playerBlocks['algo-panel'].mount(BLOCK_HOSTS['algo-panel'](),{stats:{
    bet_history:Array.from({length:18},(_,i)=>({title:'Bet '+i,bet_score:.1,reward:.2})),sources:[]}}); blocks['algo-panel'].render()`);
  assert.equal((text('algo-recent').match(/<tr>/g)||[]).length,15,'The 15 newest plays');
  assert(text('algo-recent').includes('Bet 17')&&!text('algo-recent').includes('>Bet 2<'),'Newest first, the oldest left out');
  assert(text('algo-recent').includes('<td>—</td><td class="algo-hit">▲ 20</td>'),text('algo-recent'));
  // A page older than this block hands over no options or reactions: the panel draws without them.
  assert.doesNotThrow(()=>page.run(`blocks['algo-panel']=playerBlocks['algo-panel'].mount({...BLOCK_HOSTS['algo-panel'](),
    options:undefined,reactions:undefined,moodScore:undefined,nextChoice:undefined}); blocks['algo-panel'].render()`));
  assert(text('algo-sound').includes('В этой сессии ещё нет пропусков и дослушанных'));
  // #566: a reply whose only change is the finish rate draws it; without a session the day leads; a malformed one
  // draws nothing rather than NaN.
  const summaryWith=(finish,again)=>{ page.run(`blocks['algo-panel']=${again?"blocks['algo-panel']":"playerBlocks['algo-panel'].mount(BLOCK_HOSTS['algo-panel'](),{stats:{bet_history:[],sources:[]}})"};
    blocks['algo-panel'].state().stats.finish_rate=${JSON.stringify(finish)}; blocks['algo-panel'].render()`); return page.dom.get('algo-summary').textContent };
  summaryWith(undefined);
  assert(summaryWith({session:{done:0,plays:0},day:{done:1,plays:4},week:{done:1,plays:4}},true).startsWith('Дослушано за сутки 25% · за неделю 25% · '),
    'Only the finish rate changed, and it is drawn; the day leads without a session');
  assert(!/Дослушано|NaN|undefined/.test(summaryWith({session:{plays:3},day:{done:'x',plays:4},week:{done:5,plays:2}})),
    page.dom.get('algo-summary').textContent);

  // A reaction that a full record of 15 plays lacks and that is older than its oldest play was pushed out by unheard
  // skips (which leave no reaction): it does not come back on top as if new. One made after that play is not
  // recorded yet, however old the stats snapshot or slow the worker (review of #538). plays.at is UTC.
  page.run(`var base=Date.parse('2027-01-01T12:00:00Z'); moodReactions.length=0;
    moodReactions.push({track:{queue_id:'q-old-r',videoId:'oldr',title:'Pushed out'},weight:-.5,ms:300,at:base-60000,kind:'early'},
                       {track:{queue_id:'q-new-r',videoId:'newr',title:'Just skipped'},weight:1,at:base+1000,kind:'like'},
                       {track:{queue_id:'q-new-r',videoId:'newr',title:'Just skipped'},weight:-.5,ms:300,at:base+1500,kind:'early'});
    blocks['algo-panel']=playerBlocks['algo-panel'].mount(BLOCK_HOSTS['algo-panel'](),{stats:{sources:[],
      listening:Array.from({length:15},(_,i)=>({queue_id:'u'+i,videoId:'u'+i,title:'Unheard '+i,outcome:'unheard',dwell_s:0,reward:null,
        at:'2027-01-01 12:00:'+String(14-i).padStart(2,'0')}))}});
    blocks['algo-panel'].render()`);
  assert(!text('algo-recent').includes('Pushed out'),text('algo-recent'));
  assert.equal((text('algo-recent').match(/>Just skipped</g)||[]).length,1,'A reaction after the oldest recorded play is still new, one row per track: '+text('algo-recent'));
  assert(/Just skipped<\/td><td[^>]*>300 мс/.test(text('algo-recent')),'The row is the newest reaction, the skip: '+text('algo-recent'));
  // One older than a reaction whose play is recorded is settled too: its event went out first (recorded and pushed
  // out, or lost when the worker restarted).
  page.run(`moodReactions.length=0;
    moodReactions.push({track:{queue_id:'q-lost',videoId:'lost',title:'Lost event'},weight:-.5,ms:300,at:base-3000,kind:'early'},
                       {track:{queue_id:'u1',videoId:'u1',title:'Unheard 1'},weight:-.5,ms:200,at:base-2000,kind:'early'});
    blocks['algo-panel']=playerBlocks['algo-panel'].mount(BLOCK_HOSTS['algo-panel'](),{stats:{sources:[],
      listening:[{queue_id:'u1',videoId:'u1',title:'Unheard 1',outcome:'early',dwell_s:.2,reaction_ms:200,reward:-.8,at:'2027-01-01 11:59:58'}]}});
    blocks['algo-panel'].render()`);
  assert(!text('algo-recent').includes('Lost event'),text('algo-recent'));
  // «Звучит как» names a recent track once, by its newest reaction: a like, then a skip of the same track.
  page.run(`moodReactions.length=0;
    moodReactions.push({track:{queue_id:'q-held',videoId:'held',title:'Held long'},weight:1,at:base,kind:'like'},
                       {track:{queue_id:'q-held',videoId:'held',title:'Held long'},weight:-.6,ms:420,at:base+5000,kind:'early'});
    cur={...cur,videoId:'sp:now',sound_near:{held:.4}}; blocks['algo-panel'].reset(); renderAlgoPanel()`);
  assert.equal((text('algo-current').match(/Звучит как «Held long»/g)||[]).length,1,text('algo-current'));
  assert(text('algo-current').includes('«Held long», пропущенный за'),text('algo-current'));
  // An option whose file failed to load is not one the page can choose.
  page.run(`exploration=[{videoId:'bad',title:'Broken file'},{videoId:'ok',title:'Good file'}];
    B.local.files.set('bad',{preloadFailed:true}); blocks['algo-panel'].reset(); renderAlgoPanel()`);
  assert(!text('algo-sound').includes('Broken file')&&text('algo-sound').includes('Good file'),text('algo-sound'));
  page.run(`B.local.files.delete('bad')`);
  // Titles are the platforms' text: escaped wherever they go.
  page.run(`moodReactions.length=0; exploration=[{videoId:'x1',title:'<img src=x onerror=alert(1)>"'}];
    cur={...cur,title:'<b>"bold"</b>',why_pick:'<i>why</i>',sources:[{platform:'youtube',kind:'radio',title:'<s>src</s>'}]};
    blocks['algo-panel'].reset(); renderAlgoPanel()`);
  for(const id of ['algo-current','algo-sound']) assert(!/<(img|b|i|s)[ >]/.test(text(id)),id+': '+text(id));

  const guest=gestureHarness('?guest');
  guest.run('renderAlgoPanel()');
  assert.equal(guest.dom.get('algo-panel').hidden,true,'Guests do not see the panel');
  await guest.run('refreshAlgoStats()');
  assert.equal(guest.run("calls.filter(c=>c.url.startsWith('/api/stats')).length"),0);
}

// #201: what moved a bet is worked out once, by the page's betContributions. The track card's reasons (choiceReasons)
// and the algorithm panel read the same values, also for an older pick that has only the saved components and prior.
async function testBetContributionsWorkedOutOnce(){
  assert(!blockSources['algo-panel'].includes('bet_prior'),'The panel keeps no copy of the fallback');
  const page=gestureHarness(); await page.start();
  assert.equal(page.run("BLOCK_HOSTS['algo-panel']().betContributions"),page.run('betContributions'),
    'The panel gets the page\'s betContributions through its host');
  page.run(`cur={queue_id:'q-old',videoId:'old',title:'Older pick',bet_score:.3,bet_prior:.06,
    bet_components:{experience:.2,game:-.1,similarity:.05,account:-.4}}; blocks['algo-panel'].reset(); renderAlgoPanel()`);
  assert.deepEqual(JSON.parse(page.run('JSON.stringify(betContributions(cur))')),
    {experience:.2,game:-.1,similarity:.05,prior:-.06,account:.6});
  assert.equal(page.run('choiceReasons(cur)'),
    'Долгий опыт ↑ · Эта сессия ↓ · Похожие треки ↑ · Исходный ранг ↓ · Твоя библиотека ↑','Card reasons as before, in Russian (#555)');
  const rows=()=>[...page.dom.get('algo-current').innerHTML.matchAll(/data-signal="(\w+)".*?<\/td><td>([^<]*)<\/td><\/tr>/g)]
    .map(([,key,points])=>key+' '+points);
  assert.deepEqual(rows(),['account +30.0','experience +10.0','game −5.0','prior −3.0','similarity +2.5'],
    'The panel shows the same signals, strongest first, as before');
  // The panel draws what the host's function returns, not a calculation of its own.
  page.run(`blocks['algo-panel']=playerBlocks['algo-panel'].mount({...BLOCK_HOSTS['algo-panel'](),
    betContributions:()=>({calibration:-.2})}); blocks['algo-panel'].render()`);
  assert.deepEqual(rows(),['calibration −10.0']);
  // A page older than the block passes no betContributions (the block can load a moment before the page code is
  // replaced): the panel draws without a breakdown instead of throwing.
  assert.doesNotThrow(()=>page.run(`blocks['algo-panel']=playerBlocks['algo-panel'].mount({...BLOCK_HOSTS['algo-panel'](),
    betContributions:undefined}); blocks['algo-panel'].render()`));
  assert(!page.dom.get('algo-current').innerHTML.includes('data-signal'),'No breakdown, and no line saying so (#538)');
}

// The stats read must not pile onto a busy worker: the wait between reads counts from the end of the previous one,
// whether it was answered or failed. Before the first track the panel reads too; the worker holds the collection back
// while it picks its first track after a start (player.stats).
async function testAlgorithmPanelStatsCadence(){
  function cadence(fails){
    const page=gestureHarness();
    page.run(`
      var clockNow=1e6, statsAsked=[], statsUrls=[], statsEnded=[], statsOpen=[]; Date.now=()=>clockNow;
      api=async(url,body)=>{
        calls.push({url,body});
        if(!url.startsWith('/api/stats')) return [];
        statsAsked.push(clockNow); statsUrls.push(url);
        if(${fails}){ statsEnded.push(clockNow); throw new Error('HTTP 500') }
        return new Promise(resolve=>statsOpen.push({at:clockNow+30000,resolve}));
      };
    `);
    return {page,
      // What the page's 2 s timer does. An open request gets its answer 30 s after it was asked.
      async run(seconds){
        for(let passed=0;passed<seconds;passed+=2){
          page.run(`clockNow+=2000;
            for(const open of statsOpen.splice(0)){
              if(open.at>clockNow) statsOpen.push(open);
              else{ statsEnded.push(clockNow); open.resolve({bet_history:[],sources:[]}) }
            }`);
          await settle(); await settle();
          page.run('refreshAlgoStats()');
          await settle(); await settle();
        }
      },
      // For every read after the first: how long after the end of the previous read it started.
      waits(){
        const asked=JSON.parse(page.run('JSON.stringify(statsAsked)')), ended=JSON.parse(page.run('JSON.stringify(statsEnded)'));
        return asked.slice(1).map((at,i)=>at-ended[i]);
      },
      asked:()=>page.run('statsAsked.length'), urls:()=>JSON.parse(page.run('JSON.stringify(statsUrls)'))};
  }
  // The panel reads also while the page waits for its first track (issue #135): the worker itself starts no
  // collection during its first pick, so an empty queue shows its numbers and not "Loading…" for a minute and a half.
  const slow=cadence(false);
  await slow.run(2);
  assert.equal(slow.asked(),1,'The panel reads at once, with no track yet');
  await slow.run(58);
  assert(slow.urls().every(url=>url==='/api/stats'),'Without a track nothing asks for a fresh collection: '+slow.urls());
  const before=slow.asked();
  slow.page.run('cur=tracks[0]');
  await slow.run(180);
  assert(slow.asked()-before>=3,'The panel still reads the stats: '+slow.asked());
  // waits()[i] is the pause before read i+1. The read for the new track (read `before`) comes at once; all others wait.
  const pauses=slow.waits();
  assert(pauses.slice(0,before-1).concat(pauses.slice(before)).every(wait=>wait>=15000),
    'A 30 s answer is followed by 15 s without a request: '+pauses);
  assert.equal(slow.urls()[before],'/api/stats?fresh=1','A new track asks the worker for numbers collected after it');
  assert(slow.urls().slice(before+1).every(url=>url==='/api/stats'),'Later reads of the same track take the snapshot: '+slow.urls());

  const failing=cadence(true);
  failing.page.run('cur=tracks[0]');
  await failing.run(60);
  const waits=failing.waits();
  assert(waits.length>=2,'A failed read is tried again: '+waits);
  assert(waits[0]>=6000,'The one re-read after a new track: '+waits);
  assert(waits.slice(1).every(wait=>wait>=15000),'A failing worker is asked every 15 s, not on every tick: '+waits);

  // Until the worker has collected its first snapshot it answers null: the panel keeps saying that it is loading.
  const cold=gestureHarness();
  cold.run("api=async(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/stats')?null:[] }; cur=tracks[0]");
  await cold.run('refreshAlgoStats()');
  assert.equal(cold.run("calls.filter(c=>c.url.startsWith('/api/stats')).length"),1);
  assert.equal(cold.run("blocks['algo-panel'].state().stats"),null);
  assert(cold.dom.get('algo-recent').innerHTML.includes('Загружаю'));
}

async function testDiagnosticsRequests(){
  const page=gestureHarness(); await page.start();
  page.run(`
    var releaseStats;
    api=async(url,body)=>{
      calls.push({url,body});
      if(url.startsWith('/api/stats')) return new Promise(resolve=>{releaseStats=resolve});
      if(url==='/api/track?v=a') return {};
      return [];
    };
  `);
  await page.run('savedRefresh()');
  assert.equal(page.run("calls.filter(c=>c.url.startsWith('/api/stats')).length"),0);
  page.run("$('dev').open=true; var pendingRefresh=savedRefresh()");
  await settle(); await page.run('savedRefresh()');
  assert.equal(page.run("calls.filter(c=>c.url.startsWith('/api/stats')).length"),1);
  page.run("releaseStats({counts:{},sources:[]})"); await page.run('pendingRefresh');
  // Issue #193: the notes listed from GET /api/feedback were never shown, and that request waits on the database.
  assert.equal(page.run("calls.some(c=>c.url.startsWith('/api/feedback'))"),false,'Open diagnostics do not ask for feedback notes');
  // Until the worker has collected its first snapshot it answers null: the view draws without the numbers.
  page.run("releaseStats=null; api=async(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/stats')?null:url.startsWith('/api/track')?{}:[] }");
  await page.run('savedRefresh()');
  assert.equal(page.run("calls.filter(c=>c.url.startsWith('/api/stats')).length"),2);
  assert.equal(page.run('S'),null);
  page.run('render()');
}

// Issue #193: the hidden tag buttons, note box and "looking" dev mode of an older design are gone. A page from before
// still hands their state over (P, devForced, N, selectionLabSignature); the newer page takes the rest and plays on.
async function testOldDevUiIsGone(){
  for(const id of ['modebadge','tags','note','sent','notes']) assert(!html.includes(`id="${id}"`),'No hidden #'+id+' in the page');
  const page=gestureHarness('?dev'); await page.start();
  assert.equal(page.run('[typeof sendNote,typeof toggleDev,typeof looking,typeof devForced,typeof P,typeof N].join()'),
    'undefined,undefined,undefined,undefined,undefined,undefined','The handlers and the state of the old dev UI are gone');
  const handed=page.run('LIVE.handover()');
  assert.deepEqual(['P','devForced','selectionLabSignature'].filter(key=>key in handed),[],'The handover carries none of them');
  assert.equal(page.run('Array.isArray(LIVE.handover().N)&&LIVE.handover().N.length===0'),true,
    'A revert to a page from before #193, which reads N on every render, still finds an empty list');
  page.run(`
    var older=Object.assign(LIVE.handover(),{P:null,devForced:true,selectionLabSignature:'["q-a"]',
      N:[{at:'2026-12-01 10:00',title:'Song a',tags:'vocal',text:'a note of the older page'}]});
    poll=async()=>{};   // the command poll startClocks() starts would spin on the stub api() that answers at once
    liveAdopt(older); render();
  `);
  await settle();
  assert.deepEqual(JSON.parse(page.run("JSON.stringify({track:cur.videoId,heard:!X.audio.paused,playing:$('player-shell').dataset.playing})")),
    {track:'a',heard:true,playing:'true'},'The newer page takes an older handover over and the track plays on');
}

async function testManualSwitchFlags(){
  for(const kind of ['early','alt_x']){
    const manual=gestureHarness(); await manual.start();
    await manual.run(`nextTrack('${kind}')`);
    const marked=manual.events().filter(e=>e.manual_switch);
    assert.equal(marked.length,1);
    assert.equal(marked[0].queue_id,'q-a');
    assert.equal(marked[0].queue_size,3,'Reported size is captured before shifting the next head');
  }
  for(const action of ["nextTrack('end')",'like()',"failed('файл')"]){
    const automatic=gestureHarness(); await automatic.start();
    await automatic.run(action);
    assert.equal(automatic.events().some(e=>e.manual_switch),false,'End, like and failure cannot grow the queue as manual switches');
  }

  const closed=gestureHarness(); await closed.start(); closed.fire('pagehide');
  assert.equal(closed.beacons().length,1);
  assert.equal(!!closed.beacons()[0].manual_switch,false,'Closing the page is not a manual next');
  assert.equal(closed.beacons()[0].queue_size,3);

  const pending=gestureHarness(); await pending.start(); pending.run('altx()'); pending.fire('pagehide');
  assert.equal(pending.beacons().filter(e=>e.manual_switch).length,1,'Page close commits the pending manual event only once');
  pending.tick(200);
  assert.equal(pending.beacons().filter(e=>e.manual_switch).length,1);
  assert.equal(pending.events().filter(e=>e.manual_switch).length,0);

  const canceled=gestureHarness(); await canceled.start(); canceled.run('altx(); altx()'); canceled.fire('pagehide'); canceled.tick(200);
  assert.equal([...canceled.events(),...canceled.beacons()].some(e=>e.manual_switch),false,'A rolled-back double gesture cannot grow the queue');
}

async function testOrderedEventDelivery(){
  for(const kind of ['end','early']){
    const ordered=gestureHarness(); await ordered.start();
    ordered.run(`
      var releaseAdvance;
      api=(url,body)=>{ calls.push({url,body});
        return url==='/api/event'&&body.kind==='${kind}' ?
          new Promise(resolve=>{releaseAdvance=resolve}) : Promise.resolve([]) };
      nextTrack('${kind}');
    `);
    assert.equal(ordered.run('cur.videoId'),'b','Audio switches while advance delivery is held');
    assert.equal(ordered.run('X.audio.paused'),false);
    assert.deepEqual(ordered.events().map(e=>[e.kind,e.videoId]),[[kind,'a']],'Advance POST begins immediately, new start waits');
    ordered.run('releaseAdvance({ok:true})');
    await ordered.run('eventDelivery');
    assert.deepEqual(ordered.events().map(e=>[e.kind,e.videoId]),[[kind,'a'],['start','b']]);
  }

  const tentative=gestureHarness(); await tentative.start();
  tentative.run(`
    var releaseAdvance;
    api=(url,body)=>{ calls.push({url,body});
      return url==='/api/event'&&body.kind==='early' ?
        new Promise(resolve=>{releaseAdvance=resolve}) : Promise.resolve([]) };
    altx();
  `);
  assert.equal(tentative.run('cur.videoId'),'b');
  assert.equal(tentative.run('X.audio.paused'),false);
  assert.equal(tentative.events().length,0);
  tentative.tick(200);
  assert.deepEqual(tentative.events().map(e=>[e.kind,e.videoId]),[['early','a']]);
  tentative.run('releaseAdvance({ok:true})');
  await tentative.run('eventDelivery');
  assert.deepEqual(tentative.events().map(e=>[e.kind,e.videoId]),[['early','a'],['start','b']],'Committed preview start waits for the captured manual receipt');

  for(const failure of ['return Promise.reject(new Error("offline"))','throw new Error("offline")']){
    const recovered=gestureHarness(); await recovered.start();
    recovered.run(`
      api=(url,body)=>{ calls.push({url,body}); if(url==='/api/event'&&body.kind==='end'){${failure}} return Promise.resolve([]) };
      nextTrack('end');
    `);
    assert.equal(recovered.run('X.audio.paused'),false);
    await recovered.run('eventDelivery');
    await recovered.run("ev('like')");
    assert.deepEqual(recovered.events().map(e=>[e.kind,e.videoId]),[['end','a'],['start','b'],['like','b']],'Rejected delivery cannot poison subsequent queued events');
  }
}

async function testFailedPreloadRecovery(){
  const repaired=gestureHarness(); await repaired.start();
  repaired.run(`
    var broken=B.local.files.get('b'), nativePlay=broken.play, reloads=0;
    broken.error={code:4}; broken.listeners.error();
    broken.load=function(){reloads++; this.error=null};
    broken.play=function(){ return this.error ? Promise.reject(Object.assign(new Error('missing preload'),{name:'NotSupportedError'})) : nativePlay.call(this) };
  `);
  assert.equal(repaired.events().length,0,'Inactive preload failure cannot consume a queued item');
  await repaired.run("nextTrack('end')"); await settle(); await repaired.run('eventDelivery');
  assert.equal(repaired.run('reloads'),1,'Selecting a failed preload must reload the repaired source');
  assert.equal(repaired.run('broken.src'),'/audio/b');
  assert.equal(repaired.run('cur.videoId'),'b');
  assert.equal(repaired.run('X.audio.paused'),false);
  assert.equal(repaired.events().some(e=>e.kind.startsWith('unplayable:')),false);

  const unsupported=gestureHarness(); await unsupported.start();
  unsupported.run(`
    var broken=B.local.files.get('b');
    broken.play=()=>Promise.reject(Object.assign(new Error('unsupported file'),{name:'NotSupportedError'}));
    nextTrack('end');
  `);
  await settle(); await unsupported.run('eventDelivery');
  assert.equal(unsupported.run('cur.videoId'),'c','An unsupported active file must advance to the next FIFO head');
  assert(unsupported.dom.get('notice').textContent.includes('Song b'));
  assert(unsupported.dom.get('notice').textContent.includes('Unsupported'));
  assert(unsupported.events().some(e=>e.kind.startsWith('unplayable:')&&e.queue_id==='q-b'));
  unsupported.run('broken.listeners.error()');
  await settle(); await unsupported.run('eventDelivery');
  assert.equal(unsupported.events().filter(e=>e.kind.startsWith('unplayable:')&&e.queue_id==='q-b').length,1,'Promise rejection and native error must not skip twice');

  const cold=gestureHarness();
  cold.run("q=[]; api=()=>Promise.reject(new Error('first queue request failed'))");
  await cold.run('play()');
  assert(cold.dom.get('status').textContent.includes('Пробую снова'));
  cold.run('api=async()=>[...tracks]');
  await cold.run('refill()');
  cold.tick(1000); await settle();
  assert.equal(cold.run('cur.videoId'),'a','A failed first queue request must retry the already-filled FIFO');
  assert.equal(cold.run('X.audio.paused'),false);
  assert.deepEqual(JSON.parse(cold.run('JSON.stringify(q.map(queueKey))')),['q-b','q-c','q-d']);

  const appended=gestureHarness();
  appended.run(`
    q=[]; api=async()=>[...tracks];
    var savedPrime=primeQueue;
    primeQueue=()=>{primeQueue=savedPrime; throw new Error('first preload failed after append')};
  `);
  await appended.run('play()');
  assert.equal(appended.run('q.length'),4);
  appended.tick(1000); await settle();
  assert.equal(appended.run('cur.videoId'),'a','A rejected initial refill after append cannot strand the populated queue');
}

function testPlatformPresentation(){
  const view=gestureHarness();
  view.run(`
    cur={queue_id:'presentation',videoId:'presentation',title:'Song',artists:'Uploader & <Artist>',platform:'soundcloud',audio_platform:'youtube',
      url:'https://soundcloud.com/uploader/song',source_url:'https://music.youtube.com/watch?v=fixture&list=radio'};
    showTrack(); render();
  `);
  const artist=view.dom.get('artist').innerHTML;
  assert(artist.includes('Uploader &amp; &lt;Artist&gt;'));
  assert.equal(view.dom.get('artist').textContent,'Uploader & <Artist>','Header contains only artist, not verbose platform metadata');
  assert(view.run("chartNodes.get('q:presentation').title.textContent").includes('Звук: YouTube Music'));
  assert(view.run("chartNodes.get('q:presentation').title.textContent").includes('Каталог: SoundCloud'));
  view.run("cur={...cur,platform:'spotify',audio_platform:'soundcloud',url:'https://open.spotify.com/track/fixture',source_url:'https://soundcloud.com/actual/audio'}; showTrack(); render()");
  assert(view.run("chartNodes.get('q:presentation').title.textContent").includes('Звук: SoundCloud'));
  assert(view.run("chartNodes.get('q:presentation').title.textContent").includes('Каталог: Spotify'));
  view.run('delete cur.audio_platform; showTrack(); render()');
  assert(view.run("chartNodes.get('q:presentation').title.textContent").includes('Звук: локальный файл'));

  for(const url of ['javascript:alert(1)','https://soundcloud.com.evil.invalid/song',
                    'https://user@soundcloud.com/song','https://soundcloud.com:8443/song',
                    'https://soundcloud.com/" onclick="alert(1)']){
    view.run(`cur={...cur,platform:'soundcloud',audio_platform:'soundcloud',url:${JSON.stringify(url)},source_url:${JSON.stringify(url)}}; showTrack()`);
    const safe=view.dom.get('artist').innerHTML;
    assert(!safe.includes('" onclick="'));
    assert(!safe.includes('<script'));
    if(!url.includes('/"')) assert(!safe.includes('<a '),'Untrusted URL cannot become a clickable platform credit');
  }
  assert.equal(view.run('platformLink("https://music.youtube.com/watch?v=x", "soundcloud", "SoundCloud")'),'SoundCloud','URL host must match the claimed platform');

  view.run(`
    W={platform_feedback:[
      {platform:'youtube',status:'confirmed'},
      {platform:'youtube',status:'sent_unconfirmed'},
      {platform:'spotify',status:'unsupported'},
      {platform:'soundcloud',status:'failed',error:'403 "blocked" <denied> & retry'},
      {platform:'soundcloud',status:'sending'}]};
    render();
  `);
  const feedback=view.dom.get('platform-feedback').innerHTML;
  for(const label of ['YouTube Music: история подтверждена','YouTube Music: отправка без подтверждения',
                      'Spotify: локальная история недоступна','SoundCloud: ошибка','SoundCloud: отправляется']) assert(feedback.includes(label));
  assert(feedback.includes('title="403 &quot;blocked&quot; &lt;denied&gt; &amp; retry"'));
  assert(!feedback.includes('рекомендации обучены'));
  view.run('W=null; render()');
  assert.equal(view.dom.get('platform-feedback').innerHTML,'','Feedback from the previous track is cleared');
  view.run("cur={...cur,platform:'tiktok',audio_platform:'tiktok',excerpt:true,url:'https://www.tiktok.com/music/original-123',source_url:'https://www.tiktok.com/music/original-123'};showTrack();render()");
  assert(view.dom.get('artist').textContent.endsWith(' · отрывок'));
  assert(view.run("chartNodes.get('q:presentation').title.textContent").includes('Звук: TikTok · отрывок'));
  assert.equal(view.run('platformLink("https://signed.tiktokcdn.com/audio?token=private", "tiktok", "TikTok")'),'TikTok');
}

async function testPriorityChartAndStartPolicy(){
  const priority=gestureHarness(); await priority.start();
  priority.run(`
    cur.bet_score=.25; cur.start_fraction=0;
    appendQueue([{...tracks[3],bet_score:.9},{...tracks[1],bet_score:.4,start_fraction:1/3},
      {...tracks[0],bet_score:9,start_fraction:1/3}]);
  `);
  assert.deepEqual(JSON.parse(priority.run('JSON.stringify(q.map(queueKey))')),['q-d','q-b','q-c'],'Server priority reorders members while missing stale-response members survive');
  assert.equal(priority.run('cur.start_fraction'),0,'Polling cannot change the current start policy');
  assert.equal(priority.run('X.pos()'),20);
  assert.equal(priority.run('eventData("early").bet_score'),.25);
  priority.run(`
    S={counts:{pool:4,liked:0,disliked:0},sources:[],bet_history:[{queue_id:'past',videoId:'past',title:'Past song',bet_score:-.8,reward:.7}]};
    render(); var barGroup=chartNodes.get('q:q-b').g, row=chartNodes.get('q:q-b').row, color=row.style.borderLeftColor;
    var oldTransform=barGroup.style.transform;
    appendQueue([{...tracks[1],bet_score:1.4},{...tracks[3],bet_score:.6},{...tracks[2],bet_score:-.2},
      {queue_id:'unknown',videoId:'unknown',title:'Unknown forecast'}]); render();
  `);
  assert.equal(priority.run("chartNodes.get('q:q-b').g===barGroup"),true,'Chart bar identity survives repricing/reordering');
  assert.equal(priority.run("chartNodes.get('q:q-b').row===row"),true,'Track row identity survives reordering');
  assert.equal(priority.run("row.style.borderLeftColor===color"),true,'Track color survives reordering');
  assert.notEqual(priority.run('barGroup.style.transform'),priority.run('oldTransform'));
  assert(priority.run("chartNodes.get('q:q-b').title.textContent").includes('Ставка 100'));
  assert.equal(priority.run("Number(chartNodes.get('q:q-b').bar.getAttribute('height'))"),priority.run('chartTimeline.baseline'));
  assert(!priority.run("chartNodes.get('q:q-b').title.textContent").includes('%'));
  assert.equal(priority.run("chartNodes.get('q:unknown').g.getAttribute('data-unknown')"),'true');
  assert.equal(priority.run("chartNodes.get('q:unknown').bar.getAttribute('height')"),'0');
  assert(priority.run("chartNodes.get('q:unknown').title.textContent").includes('Ставки ещё нет'));
  assert.equal(priority.run("chartNodes.has('q:past')"),false,'History is separate from the current queue graph');
  assert(priority.dom.get('bet-history').innerHTML.includes('Past song'));
  assert(priority.dom.get('bet-history').innerHTML.includes('>85<'));
  assert.equal(priority.dom.get('bet-max').textContent,'100');
  assert.equal(priority.dom.get('bet-min').textContent,'0');
  assert(Math.abs(Number(priority.run("chartNodes.get('q:q-c').bar.getAttribute('height')"))/priority.run('chartTimeline.baseline')-.4)<1e-9);
  assert.equal(priority.run('stakePoints(.2)'),60);
  assert.equal(priority.run('stakePoints(0)'),50);
  assert.equal(priority.run('stakePoints(-1)'),0);
  assert.equal(priority.run('stakePoints(1)'),100);
  assert.equal(priority.run('stakePoints(-2)'),0);
  assert.equal(priority.run('stakePoints(NaN)'),null);
  assert.equal(priority.run("choiceReasons({bet_contributions:{game:-.18,similarity:.03,account:0}})"),
    'Эта сессия ↓ · Похожие треки ↑');
  assert.equal(priority.run("choiceReasons({bet_components:{experience:0,account:0},bet_prior:0})"),
    'Твоя библиотека ↑');
  assert.equal(priority.run("choiceReasons({platform:'spotify',sources:[{title:'Playlist'}]})"),'');

  const immediate=gestureHarness(); await immediate.start();
  immediate.run('tracks[1].start_fraction=1/3; tracks[1].start_moment=100/3; tracks[1].bet_score=-.33; altx()');
  assert(Math.abs(immediate.run('X.pos()')-100/3)<1e-6);
  assert.equal(immediate.run('dwell'),0);
  assert.equal(immediate.run('halfskip'),true);
  assert.equal(immediate.run('altxGesture.previewStart.bet_score'),-.33);
  assert.equal(immediate.run('altxGesture.previewStart.start_moment'),100/3);
  immediate.tick(100); immediate.run('altx(); X.audio.listeners.loadedmetadata()');
  assert.equal(immediate.run('cur.videoId'),'a');
  assert.equal(immediate.run('X.pos()'),44,'Rollback preserves exact old snapshot and cancels pending prefix seek');
  assert.equal(immediate.run('dwell'),3);

  const metadata=gestureHarness(); await metadata.start();
  metadata.run(`
    tracks[1].start_fraction=1/3;
    var prepared=B.local.files.get('b'); prepared.duration=NaN; prepared.play=function(){this.paused=false;return Promise.resolve()};
    nextTrack('end');
  `);
  assert.equal(metadata.run('X.pos()'),0);
  metadata.run('prepared.duration=120; prepared.listeners.loadedmetadata(); prepared.listeners.playing()');
  assert.equal(metadata.run('X.pos()'),40);
  assert.equal(metadata.run('dwell'),0);
  assert.equal(metadata.run('halfskip'),true);
  metadata.run('prepared.currentTime=45; prepared.listeners.loadedmetadata(); B.local.play()');
  assert.equal(metadata.run('X.pos()'),45,'Metadata/resume cannot repeat the automatic start seek');

  const nonblocking=gestureHarness(); await nonblocking.start();
  nonblocking.run('var draws=0, originalChart=renderChart; renderChart=()=>{draws++;originalChart()}; showQueue=savedQueueView; altx()');
  assert.equal(nonblocking.run('cur.videoId'),'b');
  assert.equal(nonblocking.run('X.audio.paused'),false);
  assert.equal(nonblocking.run('draws'),0,'Audio control cannot wait for chart/layout animation');
  nonblocking.flushFrames();
  assert.equal(nonblocking.run('draws'),1);
  // CSS turns every animation and transition off. The only motion is element.animate() in the code (the page flip and
  // the Alt+X transition), and it is left out under reduced motion.
  assert(script.includes("matchMedia?.('(prefers-reduced-motion: reduce)').matches"));
}

async function testColoredTrackList(){
  const all=gestureHarness(); await all.start();
  all.run(`
    q=Array.from({length:25},(_,i)=>({queue_id:'whole-'+i,videoId:'whole-'+i,
      title:'Трек '+i+(i===3?' '+('ОченьДлинноеНазваниеБезОбрезки '.repeat(12)):''),artists:'Artist '+i,
      bet_score:i/25-.5,platform:'soundcloud',audio_platform:'youtube',sources:[
        {id:'search-'+i,platform:'soundcloud',kind:'search',title:'Melodic search '+i},
        {id:'list-'+i,platform:'spotify',kind:'playlist',title:'Playlist & <name> '+i},
        {id:'old-'+i,platform:'soundcloud',kind:'historical',title:'Historical ignored'}]}));
    cur.sources=[{id:'old-current',platform:'youtube',kind:'historical',title:'Old record'}];
    W={videoId:cur.videoId,sources:[{id:'radio-current',platform:'youtube',kind:'radio',title:'Actual Radio'}]};
    $('queue-plot').getBoundingClientRect=()=>({width:620}); render();
  `);
  assert.equal(all.dom.get('bet-bars').children.length,26,'All 25 waiting tracks and current have bars');
  assert.equal(all.dom.get('track-list').children.length,26);
  assert.equal(all.dom.get('track-list').children[0],all.dom.get('track-current'));
  assert.equal(all.run('chartNodes.size'),26);
  assert(!html.includes('id="bet-line"'));
  for(let i=0;i<25;i++){
    const n=all.run(`chartNodes.get('q:whole-${i}')`);
    assert(n.name.textContent.includes('Трек '+i));
    assert.equal(n.row,all.dom.get('track-list').children[i+1]);
    assert.equal(n.g.children.length,3,'The graph carries the bar, its stake and a tooltip');
    assert.equal(n.value.textContent,all.run(`stakeText(q[${i}].bet_score)`));
    assert.equal(n.segment.getAttribute('height'),'6','Duration stays below the bet graph');
    assert.equal(n.g.parentNode,all.dom.get('bet-bars'));
    assert.deepEqual([n.g,n.segment,n.row].map(element=>element.getAttribute('data-platform')),
      ['soundcloud','soundcloud','soundcloud'],'The theme follows the catalog across audio providers');
    assert.equal(n.row.style.borderLeftColor,'var(--platform-accent, '+n.color+')');
    assert.equal(n.segment.getAttribute('stroke'),n.color);
    assert.equal(n.bar.getAttribute('fill'),n.color);
    assert.equal(n.details.getAttribute('popover'),n.inside?null:'auto','Narrow bars expose full details through a compact label');
    const origins=n.source.children.map(mark=>mark.getAttribute('aria-label'));
    assert(origins.includes('SoundCloud · Поиск · Melodic search '+i));
    assert(origins.includes('Spotify · Плейлист · Playlist & <name> '+i));
    assert(!origins.some(label=>label.includes('Historical ignored')));
    assert.deepEqual(n.source.children[0].children.map(icon=>icon.getAttribute('data-mark')),['soundcloud','search']);
    assert.deepEqual(n.platforms.children.map(mark=>mark.getAttribute('title')),['Звук: YouTube Music','Каталог: SoundCloud']);
    assert.equal(n.details.children[0].children[2].children.length,3,'Secondary info shares a responsive grid');
  }
  assert(all.run("chartNodes.get('q:whole-3').name.textContent").includes('ОченьДлинноеНазваниеБезОбрезки '.repeat(12)));
  assert(all.dom.get('track-current-origins').children.some(mark=>
    mark.getAttribute('aria-label')==='YouTube Music · Рекомендации · Радио · Actual Radio'));
  assert.equal(all.run('new Set([...chartNodes.values()].map(n=>n.color)).size'),26);
  assert.equal(all.run("provenanceText({platform:'spotify',sources:[{platform:'spotify',kind:'artist',title:'Actual Artist'}]})"),'Spotify · Каталог исполнителя · Actual Artist');
  assert.equal(all.run("provenanceText({platform:'spotify',sources:[{platform:'spotify',kind:'playlists',title:'Imported playlist'}]})"),'Spotify · Плейлист · Imported playlist');
  assert.equal(all.run("provenanceText({platform:'spotify',sources:[{platform:'spotify',kind:'playlist',title:'Spotify: плейлист Моя музыка'}]})"),'Spotify · Плейлист · Моя музыка');
  assert(all.run("provenanceText({platform:'soundcloud',sources:[{platform:'soundcloud',kind:'historical',title:'Actual legacy'}]})").includes('Другой источник · старая запись'));
  // #555: the components use short forms of the panel's signal names, on the card and the track line.
  assert.equal(all.run("componentText({bet_components:{experience:.2,game:.1,similarity:0,account:-.4}})"),
    'Опыт 60 · Сессия 55 · Похожие 50 · Библиотека 30');
  // #555: a source title loses its platform, and its kind word only where the label names the same kind.
  for(const [source,label] of [
    [{platform:'youtube',kind:'radio',title:'YouTube Music: радио Bonobo'},'YouTube Music · Рекомендации · Радио · Bonobo'],
    [{platform:'soundcloud',kind:'related',title:'SoundCloud: похожие на Burial'},'SoundCloud · Рекомендации · Похожие · Burial'],
    [{platform:'spotify',kind:'artist_catalog',title:'Spotify: каталог Idle'},'Spotify · Каталог исполнителя · Idle'],
    [{platform:'spotify',kind:'saved',title:'Spotify: сохранённые треки'},'Spotify · Библиотека · сохранённые треки'],
    [{platform:'youtube',kind:'historical',title:'YouTube Music: радио X'},'YouTube Music · Другой источник · старая запись · радио X'],
    // #559: Spotify's recommendations and top tracks read Russian, with no word twice.
    [{platform:'spotify',kind:'recommendations',title:'Spotify: рекомендации'},'Spotify · Рекомендации'],
    [{platform:'spotify',kind:'top',title:'Spotify: топ треков за месяц'},'Spotify · Топ треков · за месяц']])
    assert.equal(all.run('provenanceText('+JSON.stringify({platform:source.platform,sources:[source]})+')'),label);
  assert(all.run("provenanceText({platform:'tiktok',sources:[]})").includes('TikTok · Другой источник · не указан'));
  // Fixed scale (2026-12-08): the far end of a long queue is off the left edge and hidden.
  const coords=all.run("[...chartNodes.values()].filter(n=>n.g.getAttribute('visibility')==='visible').map(n=>Number(n.g.style.transform.match(/translate\\(([-.0-9]+)/)[1]))");
  assert(coords.length>1&&coords.length<26,'Some tracks show, the rest wait past the left edge');
  assert(coords.every((x,i)=>i===0||x<coords[i-1]),'Queue order runs from the playing edge to the left');
  assert(!html.includes('id="queue-more"'));assert(!html.includes('id="queue-tail"'));
  assert(html.indexOf('id="queue-plot"')<html.indexOf('id="track-list"'));
  assert(!html.includes('id="track-panel"'));
  const css=html.match(/<style>([\s\S]*?)<\/style>/)[1];
  assert(css.includes('background:#090909'));assert(!css.includes('gradient'));assert(!css.includes('box-shadow'));
  // #491: a CSS filter is drawn again on every frame the window draws; blur is drawn into a picture once instead.
  assert(!/(?:^|[;{\s])(?:backdrop-)?filter\s*:/.test(css),'No CSS filter in the page');
  assert(!css.includes('@keyframes'));assert(!/transition:\s*(?:transform|all|r\b)/.test(css));
  assert(css.includes('animation:none!important;transition:none!important;scroll-behavior:auto!important'));
  assert.match(css,/\.track-row\[data-inside\]\{[^}]*container:track-column \/ size[^}]*overflow:clip/);
  assert(css.includes('@container track-column (max-height:104px)'));
  all.run(`
    $('queue-plot').getBoundingClientRect=()=>({width:1100});
    cur.bet_score=.4; X.seek(0);
    q=[{...tracks[1],bet_score:.8,duration_s:100}]; render();
  `);
  const currentWidth=Number(all.run("chartNodes.get('q:q-a').bar.getAttribute('width')"));
  assert(currentWidth>=126,'At the fixed scale a 100 s track is wide enough for its full card');
  assert(Math.abs(parseFloat(all.dom.get('track-current').style.width)-currentWidth)<.001);
  const waiting=all.run("chartNodes.get('q:q-b')");
  assert.equal(waiting.row.getAttribute('data-inside'),'');
  assert(Math.abs(parseFloat(waiting.row.style.width)-Number(waiting.bar.getAttribute('width')))<.001);
  assert.equal(parseFloat(waiting.row.style.height),Number(waiting.bar.getAttribute('height')));
}

async function testTrustScaleAndImmediatePreparedResponse(){
  const early=gestureHarness(); await early.start();
  early.run(`
    api=async(url,body)=>{
      calls.push({url,body});
      return url.startsWith('/api/next') ?
        {tracks:[...q],selection_trust:12,selection_depth:1} : {};
    };
  `);
  await early.run('refill()');
  early.run(`
    S={counts:{pool:4,liked:0,disliked:0},sources:[],downloading:1,
       download_progress:[{title:'Surprise track',percent:70}]};
    fit();
  `);
  assert.equal(early.dom.get('buffer').textContent,'Сейчас играет');
  assert.equal(early.dom.get('contact-scale'),undefined,'Top Contact bar is removed in favor of playback progress');
  assert.equal(early.dom.get('bet-bars').children.length,1);
  assert.equal(early.dom.get('track-list').children.length,1);
  assert.equal(early.dom.get('loading').innerHTML,'');
  assert.equal(early.run('q.length'),3,'Earlier commitments remain available for play');
  assert.equal(early.run("B.local.files.has('b')"),true,'The hidden next track remains preloaded');
  assert(early.run("calls.some(x=>x.url.endsWith('&v=a'))"));
  early.run('calls=[]; altx()');
  assert.equal(early.run('cur.videoId'),'b');
  assert.equal(early.run('X.audio.paused'),false);
  assert.equal(early.run('calls.length'),0,'Playing the prepared response needs no request');
  early.tick(200); await early.run('refill()');
  assert.deepEqual(early.events().map(e=>[e.kind,e.videoId]),[['early','a'],['start','b']]);
  assert(early.run("calls.at(-1).url.endsWith('&v=b')"));
  early.run('selection={selection_trust:50,selection_depth:5,selection_metrics:{}}; fit()');
  assert.equal(early.dom.get('bet-bars').children.length,1);
  early.run('selection.selection_trust=51; fit()');
  assert.equal(early.dom.get('bet-bars').children.length,3);
  early.run('selection.selection_depth=1; fit()');
  assert.equal(early.dom.get('bet-bars').children.length,3,'A lower admission target does not conceal committed tracks in trust');
  early.run('selection={selection_trust:90,selection_depth:5}; fit()');
  assert.equal(early.dom.get('bet-bars').children.length,1);
}

async function testUncommittedExplorationAndMillisecondListening(){
  const view=gestureHarness(); await view.run('play()'); await settle();
  view.run(`
    var options=[{...tracks[1],queue_id:-1,exploratory:true,bet_score:.5,distances:{a:.12}},
      {...tracks[2],queue_id:-2,exploratory:true,bet_score:.48,distances:{a:.95}}];
    api=async (url,body)=>{calls.push({url,body});return url.startsWith('/api/next')?
      {tracks:[],exploration:options.map(t=>({...t})),single_next:true,selection_trust:20,selection_depth:1,selection_metrics:{}}:{}};
  `);
  await view.run('refill()');
  assert.equal(view.run('q.length'),0,'Low contact has prepared options and no committed head');
  assert.equal(view.run('visibleQueue().length'),1);
  assert.equal(view.run('visibleQueue()[0].videoId'),'c','Getting to know you shows the exploratory next track');
  view.run('options[0].distances.a=1; options[1].distances.a=.2; options[1].queue_id=-200');
  await view.run('refill()');
  assert.equal(view.run('visibleQueue()[0].videoId'),'c','Preload refresh keeps the next track already shown');
  assert.equal(view.run('visibleQueue()[0].queue_id'),-2,'The announced reserve track keeps its visual identity on refresh');
  assert.equal(view.run("B.local.files.has('b')&&B.local.files.has('c')"),true);
  view.run('calls=[]; var originalAudio=X.audio; altx()');
  assert.equal(view.run('cur.videoId'),'c','Among close bets the immediate choice maximizes difference');
  assert.equal(view.run('calls.length'),0);
  view.run('altx()');
  assert.equal(view.run('X.audio===originalAudio'),true);
  assert.equal(view.run('q.length'),0,'A restored probe does not become a queued track');
  assert.equal(view.events().length,0);
  view.tick(273); view.run("X.audio.currentTime+=.273; altx()");
  view.tick(200);
  await settle();
  assert.equal(view.events()[0].dwell,.273,'The switch captures the audible fraction before the one-second timer');
  assert.equal(view.events()[1].queue_id,-2);
}

async function testDurationTimelineAndNaturalHandoff(){
  const time=gestureHarness(); await time.start();
  time.run(`
    cur.bet_score=.8; cur.bet_contributions={game:.2}; cur.artwork_urls=['https://i.scdn.co/image/cover'];
    q=[{...tracks[1],duration_s:200,bet_score:.2}];
    selection={selection_trust:70,selection_depth:1,selection_metrics:{}};
    X.seek(0); B.local.files.get('b').duration=NaN; fit();
    const band=(id, name)=>Number(chartNodes.get('q:q-'+id).segment.getAttribute(name));
    const barRight=id=>{
      const {g,bar}=chartNodes.get('q:q-'+id);
      const center=parseFloat(g.style.transform.slice('translate('.length));
      return center+Number(bar.getAttribute('x'))+Number(bar.getAttribute('width'));
    };
  `);
  const widthA=time.run("band('a','width')"), widthB=time.run("band('b','width')");
  const columnA=time.run("Number(chartNodes.get('q:q-a').bar.getAttribute('width'))");
  const leftB=time.run("band('b','x')");
  assert(Math.abs(time.run("barRight('a')-chartTimeline.right"))<.01,'Current bar touches the right edge');
  assert.equal(parseFloat(time.dom.get('track-current').style.height),time.run('chartTimeline.baseline'));
  time.run("showTrackArtwork($('track-current-artwork'),['https://i.scdn.co/image/cover'],360,240)");
  assert.equal(time.dom.get('track-current-artwork').hidden,false);
  assert.equal(time.dom.get('track-current-artwork').children[0].getAttribute('src'),'https://i.scdn.co/image/cover');
  time.run('fit()');
  assert.deepEqual(JSON.parse(time.run(`(() => {
    const gallery=document.createElement('div');
    const originalDensity=window.devicePixelRatio;
    const caps=[1,2].map(density=>{
      window.devicePixelRatio=density;
      showTrackArtwork(gallery,['cover'],360,240);
      const image=gallery.children[0];
      image.naturalWidth=48;
      image.naturalHeight=32;
      image.onload();
      return [image.style.maxInlineSize,image.style.maxBlockSize];
    });
    window.devicePixelRatio=originalDensity;
    return JSON.stringify(caps);
  })()`)),[['48px','32px'],['24px','16px']]);
  // The large file of a cover first; YouTube's grey 120 px answer and a missing file bring back the stored one.
  assert.deepEqual(JSON.parse(time.run(`(() => {
    const gallery=document.createElement('div'), src=()=>gallery.children[0].getAttribute('src'), seen=[];
    const url='https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg';
    showTrackArtwork(gallery,[url],360,240); seen.push(src());
    Object.assign(gallery.children[0],{naturalWidth:120,naturalHeight:90}); gallery.children[0].onload(); seen.push(src());
    gallery.children[0].onload(); seen.push(gallery.children[0].style.maxInlineSize);
    showTrackArtwork(gallery,['https://i1.sndcdn.com/artworks-1-large.jpg'],360,240); seen.push(src());
    gallery.children[0].onerror(); seen.push(src(),gallery.children[0].hidden===true);
    gallery.children[0].onerror(); seen.push(gallery.children[0].hidden);
    return JSON.stringify(seen);
  })()`)),['https://i.ytimg.com/vi/abcdefghijk/maxresdefault.jpg','https://i.ytimg.com/vi/abcdefghijk/hqdefault.jpg','120px',
    'https://i1.sndcdn.com/artworks-1-t500x500.jpg','https://i1.sndcdn.com/artworks-1-large.jpg',false,true]);
  const sharper=url=>time.run(`callBlock('queue-view','sharperArtwork',${JSON.stringify(url)})`);
  assert.equal(sharper('https://lh3.googleusercontent.com/aB-c=w60-h60-l90-rj'),'https://lh3.googleusercontent.com/aB-c=w544-h544-l90-rj');
  assert.equal(sharper('https://yt3.googleusercontent.com/aB-c=w120-h120'),'https://yt3.googleusercontent.com/aB-c=w544-h544');
  for(const url of ['https://lh3.googleusercontent.com/a=w544-h544-l90-rj','https://lh3.googleusercontent.com/a=w400-h225-l90-rj','https://i.scdn.co/image/ab','https://i.ytimg.com/vi/abcdefghijk/maxresdefault.jpg','https://i1.sndcdn.com/artworks-1-original.jpg'])
    assert.equal(sharper(url),null,url);
  assert.deepEqual(JSON.parse(time.run(`
    JSON.stringify([600,400,200,100].map(width=>{
      const gallery=document.createElement('div');
      showTrackArtwork(gallery,['one','two','three'],width,300);
      return gallery.children.length;
    }))
  `)),[3,2,1,0]);
  assert(Math.abs(time.run("barRight('b')-band('a','x')"))<.01,'Waiting bar ends at the start of the current slot');
  assert(time.run("barRight('a')-barRight('b')")>columnA,'There is a gap between adjacent bars');
  assert(Math.abs(widthB/widthA-2)<.001,'Full widths mirror measured file durations');
  assert.equal(time.run("chartNodes.get('q:q-b').segment.getAttribute('data-duration')"),'known');
  time.run("X.seek(25); X.audio.listeners.seeking()");
  assert(Math.abs(time.run("barRight('a')-chartTimeline.right"))<.01);
  assert(Math.abs(time.run("band('a','width')") - .75*widthA)<.002);
  assert(Math.abs(time.run("Number(chartNodes.get('q:q-a').bar.getAttribute('width'))")-columnA+.25*widthA)<.002);
  // Fixed scale (2026-12-08): the queue slides toward the playing edge instead of stretching.
  assert(Math.abs(time.run("band('b','x')") - leftB - .25*widthA)<.002,'The queue slides right as the current track plays');
  assert(Math.abs(time.run("band('b','width')") - widthB)<.002,'A waiting track keeps its width');
  assert.equal(time.dom.get('track-current').dataset.hide,'','Full information fits at the start');
  time.run("X.seek(50); X.audio.listeners.seeking()");
  assert.equal(time.dom.get('track-current').dataset.hide,'origins');
  assert.equal(time.dom.get('track-current').dataset.compact,'true');
  assert.equal(time.dom.get('track-current').hidden,false);
  assert.equal(time.dom.get('track-current-artwork').hidden,true);
  time.run("X.seek(75); X.audio.listeners.seeking()");
  assert.equal(time.dom.get('track-current').dataset.hide,'origins media');
  assert.equal(time.dom.get('track-current').hidden,false,'M53: a thin tall strip keeps the title, sideways');
  assert.equal(time.dom.get('track-current').dataset.orient,'vertical');
  assert.equal(time.run("chartNodes.get('q:q-a').value.getAttribute('visibility')"),'visible');
  time.run("X.seek(90); X.audio.listeners.seeking()");
  assert.equal(time.dom.get('track-current').dataset.hide,'origins media components');
  assert.equal(time.run("chartNodes.get('q:q-a').value.getAttribute('visibility')"),'hidden');
  time.run("B.local.files.get('b').duration=200; X.seek(100); X.audio.listeners.timeupdate()");
  assert.equal(time.run("band('a','width')"),0);
  assert.equal(time.run("chartNodes.get('q:q-a').g.getAttribute('visibility')"),'hidden');
  assert.equal(time.dom.get('track-current').dataset.key,'q:q-a');
  assert.equal(time.dom.get('track-current-stake').textContent,'Ставка 90');
  assert.equal(time.dom.get('track-current-reasons').textContent,'Эта сессия ↑');
  assert.equal(time.dom.get('track-current').hidden,true,'Nothing stays pinned after the bar exits');
  assert.equal(time.dom.get('track-current').style.width,'0px');
  // #501: the finished track's bar leaves the chart, but its bet stays the session's record at the top.
  assert.equal(time.dom.get('bet-max').textContent,'90','The session record stays the top after its bar leaves the chart');
  assert(Math.abs(time.run("Number(chartNodes.get('q:q-b').bar.getAttribute('height'))/chartTimeline.baseline")-60/90)<1e-9);
  const atEnd=time.run("band('b','x')");
  const atEndWidth=time.run("band('b','width')");
  const nextColor=time.run("chartNodes.get('q:q-b').row.style.borderLeftColor");
  time.run("X.audio.listeners.ended(); fit()");
  assert.equal(time.run('cur.videoId'),'b');
  assert.equal(time.run('X.audio.paused'),false);
  assert.equal(time.dom.get('track-current').hidden,false,'The next track can show its details again');
  // Alone on the timeline, the next track fills it (2026-12-08: one track is where scaling starts).
  assert(Math.abs(time.run("band('b','x')")-time.run('chartTimeline.left'))<.01,'A lone track fills the timeline');
  const aloneWidth=time.run('chartTimeline.right-chartTimeline.left');
  assert(Math.abs(time.run("barRight('b')-chartTimeline.right"))<.01,'Successor touches the right edge after handoff');
  assert(Math.abs(time.run("band('b','width')")-aloneWidth)<.01);
  assert.equal(time.dom.get('track-current').style.borderLeftColor,nextColor);
  assert.equal(time.dom.get('track-list').children.length,1);
  time.run("X.seek(50); X.audio.listeners.timeupdate()");
  assert(Math.abs(time.run("band('b','width')") - .75*aloneWidth)<.002);
}

async function testBarsShowTheChanceToKeepATrack(){
  // #469 (the owner, 2026-12-31): with keep_chance from the worker a bar is the chance to keep the track; the tallest
  // visible bar is the top of the chart, against 0 (the owner, 2027-01-01, #483).
  const graph=gestureHarness(); await graph.start();
  graph.run(`
    selection={selection_trust:70,selection_depth:3,selection_metrics:{}};
    cur.bet_score=.7; cur.keep_chance=.62; q=[{...tracks[1],bet_score:.8,keep_chance:.48}]; render();
  `);
  const bars=graph.dom.get('bet-bars');
  const heights=()=>bars.children.map(group=>Number(group.children[0].getAttribute('height')));
  const labels=()=>['bet-max','bet-min'].map(id=>graph.dom.get(id).textContent);
  const baseline=graph.run('chartTimeline.baseline');
  const [current,next]=heights();
  assert.equal(current,baseline,'The tallest visible chance reaches the top');
  assert(Math.abs(next/baseline-48/62)<1e-9,'Heights are the chances, proportional to the tallest against 0');
  assert.deepEqual(labels(),['62%','0']);
  assert.equal(graph.run('chartTimeline.baseline'),baseline,'The chart keeps its height');
  assert.equal(bars.children[1].children[1].textContent,'48%');
  assert(graph.run("chartNodes.get('q:q-b').title.textContent").includes('Шанс дослушать 48%'));
  assert.equal(graph.dom.get('track-current-stake').textContent,'Шанс дослушать 62%');
  // A library track with neither a bet nor a chance keeps the percent scale and says nothing.
  graph.run('appendQueue([...q,{...tracks[3]}]); render()');
  assert.deepEqual(labels(),['62%','0']);
  assert.equal(bars.children[2].children[1].textContent,'—');
  graph.run('q=q.slice(0,1); render()');
  // A track without a chance (an older worker) brings back the bet scale for the whole chart.
  graph.run('appendQueue([...q,{...tracks[2],bet_score:.6}]); render()');
  assert.deepEqual(labels(),['90','0']);
  assert.equal(bars.children[2].children[1].textContent,'80');
  // The top is the session's record (#501): a higher chance once on screen stays the top after the zoom pushes it
  // off the left edge, and the bars on screen keep their heights against it.
  graph.run(`cur.keep_chance=.4; q=[{...tracks[1],bet_score:.8,keep_chance:.3},{...tracks[2],bet_score:.9,keep_chance:.95}]; render()`);
  assert.deepEqual(labels(),['95%','0']);
  graph.run('for(let i=0;i<4;i++) zoomTimeline(1)');
  assert.equal(bars.children[2].getAttribute('visibility'),'hidden','The zoom pushes the third track off the left edge');
  assert.equal(bars.children[1].getAttribute('visibility'),'visible');
  assert.deepEqual(labels(),['95%','0']);
  assert(Math.abs(heights()[0]/baseline-40/95)<1e-9,'The bar on screen is drawn against the record');
  assert.equal(graph.run('chartTimeline.baseline'),baseline,'The chart keeps its height');
}

// #501 (the owner, 2027-01-01): the top of the scale is the record chance of the listening session. It stays when
// better tracks have gone, rises with a better one, and a pause of 30 minutes without playback starts a new session.
async function testTimelineTopIsTheSessionRecord(){
  const graph=gestureHarness(); await graph.start();
  graph.run(`var clockNow=1e12; Date.now=()=>clockNow; var position=10; X.pos=()=>position;
    selection={selection_trust:70,selection_depth:3,selection_metrics:{}};
    cur.bet_score=.7; cur.keep_chance=.7; q=[{...tracks[1],bet_score:.6,keep_chance:.35}]; render();`);
  const bars=graph.dom.get('bet-bars');
  const heights=()=>bars.children.map(group=>Number(group.children[0].getAttribute('height')));
  const top=()=>graph.dom.get('bet-max').textContent;
  const baseline=graph.run('chartTimeline.baseline');
  assert.equal(top(),'70%');
  // The 70% track has gone: the 35% one is the tallest on screen, yet is drawn at half height under the record.
  graph.run("clockNow+=60e3; position=11; cur={...tracks[1],bet_score:.6,keep_chance:.35}; q=[{...tracks[2],bet_score:.5,keep_chance:.2}]; render()");
  assert.equal(top(),'70%','The record stays the top after its track has gone');
  assert(Math.abs(heights()[0]/baseline-.5)<1e-9,'A 35% bar is half the height of a 70% record');
  assert(Math.abs(heights()[1]/baseline-20/70)<1e-9);
  // A better track raises the record.
  graph.run("clockNow+=60e3; position=12; q=[{...tracks[2],bet_score:.9,keep_chance:.8}]; render()");
  assert.equal(top(),'80%');
  assert.equal(heights()[1],baseline);
  graph.run("clockNow+=60e3; position=13; q=[{...tracks[2],bet_score:.5,keep_chance:.2}]; render()");
  assert.equal(top(),'80%');
  // A paused page keeps nothing alive: the page still ticks every minute, but the clock stands, so after 30 minutes
  // without playback a new session starts from the bars shown.
  for(let minute=0;minute<31;minute++) graph.run('clockNow+=60e3; render()');
  assert.equal(top(),'35%','A new session starts from the tracks on screen');
  assert.equal(heights()[0],baseline);
  // Playback that goes on keeps the session, however long it lasts.
  graph.run("q=[{...tracks[2],bet_score:.9,keep_chance:.6}]; render()");
  for(let minute=0;minute<40;minute++) graph.run(`clockNow+=60e3; position=20+${minute}; render()`);
  graph.run("q=[{...tracks[2],bet_score:.5,keep_chance:.2}]; render()");
  assert.equal(top(),'60%','Forty minutes of playback are one session');
  assert.equal(graph.run('chartTimeline.baseline'),baseline,'The chart keeps its height');
}

// #501: the session's record outlives the page: a new page version, a reload or a worker restart in the middle of
// listening (a new page reads it from localStorage), unless the pause was longer than the session's gap.
async function testTimelineRecordOutlivesThePage(){
  const storage=new Map();
  const localStorage={getItem:k=>storage.has(k)?storage.get(k):null,setItem:(k,v)=>storage.set(k,String(v)),removeItem:k=>storage.delete(k)};
  // Every page reads one test clock, from its first line on.
  const clock={now:0};
  class TestDate extends Date{ static now(){ return clock.now } }
  const open=async at=>{
    clock.now=at;
    const page=gestureHarness('',null,{localStorage,Date:TestDate}); await page.start();
    page.run(`var position=10; X.pos=()=>position;
      selection={selection_trust:70,selection_depth:3,selection_metrics:{}};`);
    return page;
  };
  const base=1e12;
  const top=page=>page.dom.get('bet-max').textContent;
  const first=await open(base);
  first.run("cur.keep_chance=.75; q=[{...tracks[1],bet_score:.6,keep_chance:.3}]; render()");
  assert.equal(top(first),'75%');
  const second=await open(base+5*60e3);
  second.run("cur.keep_chance=.3; q=[{...tracks[1],bet_score:.6,keep_chance:.2}]; render()");
  assert.equal(top(second),'75%','A new page five minutes later keeps the session record');
  const later=await open(base+45*60e3);
  later.run("cur.keep_chance=.3; q=[{...tracks[1],bet_score:.6,keep_chance:.2}]; render()");
  assert.equal(top(later),'30%','After a longer pause a new page starts a new session');
  // Forty minutes of steady listening with no new record: the store follows the session, at most once a minute, so a
  // page opened five minutes after them still carries on.
  let writes=0; const setItem=localStorage.setItem; localStorage.setItem=(k,v)=>{ if(k==='adhd.stakeRecord') writes++; setItem(k,v) };
  later.run("cur.keep_chance=.65; render()");
  for(let second=0;second<40*60;second++) { clock.now+=1e3; later.run(`position=20+${second}/100; updateChartProgress()`) };
  assert(writes>=40&&writes<=45,'The record is written about once a minute while it plays, not every second: '+writes);
  localStorage.setItem=setItem;
  const resumed=await open(base+90*60e3);
  resumed.run("cur.keep_chance=.3; q=[{...tracks[1],bet_score:.6,keep_chance:.2}]; render()");
  assert.equal(top(resumed),'65%','A page five minutes after long listening keeps the session record');
  // A stored record out of range (a corrupt store) is held to 0-100 %.
  storage.set('adhd.stakeRecord',JSON.stringify({keep:1e9,bet:null,at:base+95*60e3}));
  const clamped=await open(base+96*60e3);
  clamped.run("cur.keep_chance=.3; render()");
  assert.equal(top(clamped),'100%');
  // In the list layout (a tall, narrow window) playback still keeps the session alive.
  const listed=await open(base+200*60e3);
  listed.run("cur.keep_chance=.7; q=[{...tracks[1],bet_score:.6,keep_chance:.3}]; render(); chartTimeline=null");
  for(let minute=0;minute<40;minute++) { clock.now+=60e3; listed.run(`position=20+${minute}; updateChartProgress()`) };
  listed.run("cur.keep_chance=.3; render()");
  assert.equal(top(listed),'70%','Listening in the list layout is still the same session');
}

async function testBetGraphRescalesOnQueueGrowth(){
  const graph=gestureHarness(); await graph.start();
  graph.run(`
    selection={selection_trust:70,selection_depth:3,selection_metrics:{}};
    cur.bet_score=.6; q=[{...tracks[1],bet_score:.6}]; render();
  `);
  const bars=graph.dom.get('bet-bars');
  const heights=()=>bars.children.map(group=>Number(group.children[0].getAttribute('height')));
  const labels=()=>['bet-max','bet-min'].map(id=>graph.dom.get(id).textContent);
  const baseline=graph.run('chartTimeline.baseline');
  assert.deepEqual(heights(),[baseline,baseline]);

  graph.run('appendQueue([...q,{...tracks[2],bet_score:.604}]); render()');
  const [c80,f80,m802]=heights();
  assert.equal(m802,baseline,'A higher bet that rounds to the same whole point takes the top alone');
  assert(Math.abs(c80/baseline-80/80.2)<1e-9&&Math.abs(f80/baseline-80/80.2)<1e-9,'Lower bets scale proportionally against a 0 baseline');
  assert.deepEqual(labels(),['80.2','0']);
  assert.equal(bars.children[2].children[1].textContent,'80','Track labels keep their whole-point format');

  graph.run('appendQueue([...q,{...tracks[3],bet_score:.62}]); render()');
  const [current,first,formerMax,newMax]=heights();
  assert.equal(newMax,baseline);
  assert(Math.abs(current/baseline-80/81)<1e-9&&Math.abs(first/baseline-80/81)<1e-9);
  assert(Math.abs(formerMax/baseline-80.2/81)<1e-9,'The previous maximum takes its proportional height in the new 0-to-max range');
  assert.deepEqual(labels(),['81','0']);

  // Regression: in a 2-track view (Bet 87 current, Bet 84 next), the lower-bet next track keeps its proportional height and visible inside info.
  graph.run('cur.bet_score=.74; q=[{...tracks[1],bet_score:.68}]; X.pos=()=>44; render()');
  const [h87,h84]=heights();
  assert.deepEqual(labels(),['87','0']);
  assert.equal(h87,baseline);
  assert(Math.abs(h84/baseline-84/87)<1e-9);
  assert.equal(graph.run("chartNodes.get('q:q-b').row.getAttribute('data-inside')"),'','Next track keeps its info card inside the column');
}

// #264 (the owner 2026-12-29): the current track's card takes its background from the track. A blurred copy of its own
// cover tinted with a colour from that cover; without a cover, a colour from the track's name. The same track always
// looks the same, two tracks look different even when they come from one platform.
async function testTrackCardBackgroundFollowsTheTrack(){
  const page=gestureHarness(); await page.start();
  const stage=()=>page.run("blocks['track-stage']"), ambient=page.run('document').getElementById('track-ambient'), row=page.run('document').getElementById('track-current');
  const accent=()=>row.style.setProperty?null:row.style['--track-accent'];
  // Pure colour rules.
  const a={artists:'Northern Relay',title:'Amber Lines'}, b={artists:'Mira Holt Trio',title:'Basalt'};
  assert.equal(stage().nameColor(a),stage().nameColor({...a}),'The same name always gives the same colour');
  assert.notEqual(stage().nameColor(a),stage().nameColor(b),'Two names give two colours');
  assert.match(stage().nameColor(a),/^hsl\(\d+ 52% 62%\)$/);
  const pixels=(...rgb)=>{ const data=[]; for(let i=0;i<64;i++){ const [r,g,bb]=rgb[i%rgb.length]; data.push(r,g,bb,255) } return data };
  assert.match(stage().coverColor(pixels([20,60,200],[20,60,200],[230,230,230])),/^hsl\(22[0-9] /,'A blue cover gives a blue accent');
  assert.match(stage().coverColor(pixels([200,40,30])),/^hsl\((?:[0-9]|[12][0-9]) /,'A red cover gives a red accent');
  assert.equal(stage().coverColor(pixels([40,40,40],[200,200,200])),null,'A grey cover leaves the colour to the name');

  // A track with a cover: the cover is asked for with CORS (so its colour can be read), shown behind the text.
  page.run("cur.artists='Northern Relay'; cur.title='Amber Lines'; cur.artwork_urls=['https://i.ytimg.com/vi/aaaaaaaaaaa/hqdefault.jpg']; fit()");
  let image=ambient.children[0];
  assert.equal(row.dataset.ambient,'','The card shows the track behind its text');
  assert.equal(ambient.children.length,0,'The cover appears once it has loaded');
  const loading=page.run("blocks['track-stage']").shownColor();
  assert.equal(loading,stage().nameColor(a),'Until the cover is read the name gives the colour');
  assert.equal(accent(),stage().nameColor(a));
  // The image the block asked for is not in the DOM yet: reach it through the next load (onload is its own property).
  const created=[]; const realCreate=page.run('document.createElement');
  page.run('document').createElement=tag=>{ const e=realCreate(tag); if(tag==='img') created.push(e); return e };
  page.run("cur.videoId='other-cover'; cur.artwork_urls=['https://i.ytimg.com/vi/bbbbbbbbbbb/hqdefault.jpg']; fit()");
  assert.equal(created.length,1); image=created[0];
  assert.equal(image.crossOrigin,'anonymous','The cover is asked for with CORS first');
  assert.equal(image.getAttribute('referrerpolicy'),'no-referrer');
  assert.equal(image.getAttribute('src'),'https://i.ytimg.com/vi/bbbbbbbbbbb/hqdefault.jpg');
  image.onerror();   // a cover host without CORS
  assert.equal(created.length,2,'Without CORS the cover is asked for again as a plain picture');
  assert.equal(created[1].crossOrigin,undefined);
  created[1].onload();
  assert.deepEqual(ambient.children,[created[1]],'The cover fills the background');
  assert.equal(ambient.dataset.cover,'shown');
  assert.equal(ambient.dataset.source,'name','A cover that cannot be read leaves the colour to the name');
  // Another track replaces the picture and the colour; a late answer about the old track changes nothing.
  page.run("cur.videoId='third'; cur.artists='Mira Holt Trio'; cur.title='Basalt'; cur.artwork_urls=['https://i.scdn.co/image/basalt']; fit()");
  const third=created.at(-1);
  created[1].onload(); created[0].onload();
  assert.deepEqual(ambient.children,[created[1]],'Until the new cover loads the old one stays, a late answer changes nothing');
  assert.equal(accent(),stage().nameColor({...a,videoId:'other-cover'}),'The old cover keeps its colour while it is on show');
  third.onload();
  assert.equal(accent(),stage().nameColor(b),'The colour changes together with the cover');
  assert.deepEqual(ambient.children,[third],'The new cover replaces the old one');
  // A cover that fails both ways leaves only the colour.
  page.run("cur.videoId='broken'; cur.artwork_urls=['https://i.scdn.co/image/broken']; fit()");
  created.at(-1).onerror(); created.at(-1).onerror();
  assert.equal(ambient.children.length,0,'A cover that does not load leaves the tinted colour alone');
  assert.equal(ambient.dataset.cover,'failed');
  const asked=created.length; page.run('fit(); fit()');
  assert.equal(created.length,asked,'A cover that failed is not asked for again on every redraw');
  // The next address is tried when the first fails.
  page.run("cur.videoId='two'; cur.artwork_urls=['https://i.scdn.co/image/gone','https://i.scdn.co/image/good']; fit()");
  created.at(-1).onerror(); created.at(-1).onerror();
  assert.equal(created.at(-1).getAttribute('src'),'https://i.scdn.co/image/good'); assert.equal(created.at(-1).crossOrigin,'anonymous');
  created.at(-1).onload(); assert.equal(ambient.dataset.cover,'shown');
  // The fade (agreed with the owner 2026-12-30): the new cover fades in over the old one, which goes when it ends.
  const fades=[]; let calm=false;
  const live=page.run('document').createElement;
  page.run('document').createElement=tag=>{ const e=live(tag); e.animate=(frames,options)=>{ const fade={e,frames,options}; fades.push(fade); return fade }; return e };
  page.run('window').matchMedia=()=>({matches:calm});
  const to=name=>{ page.run(`cur.videoId='${name}'; cur.artwork_urls=['https://i.scdn.co/image/${name}']; fit()`); return created.at(-1) };
  const good=ambient.children[0], one=to('one'); one.onload();
  assert.deepEqual(ambient.children,[good,one],'The old cover stays under the new one'); assert.equal(fades.length,1);
  assert.equal(fades[0].options.duration,700); assert.equal(fades[0].frames[0].opacity,0);
  const two=to('skip2'); two.onload(); const skip3=to('skip3'); skip3.onload();
  assert.equal(ambient.children.at(-1),skip3); assert(ambient.children.length<=3,'A series of skips does not pile up covers');
  fades[0].onfinish(); assert.equal(ambient.children.at(-1),skip3,'An older fade that ends takes nothing newer away');
  fades[2].onfinish(); assert.deepEqual(ambient.children,[skip3]);
  const loads=created.length; to('never'); to('skip3');
  assert.equal(created.length,loads+1,'An undone skip keeps the cover still on show'); assert.equal(ambient.dataset.cover,'shown'); assert.equal(fades.length,3);
  calm=true; const still=to('still'); still.onload();
  assert.equal(fades.length,3,'Reduced motion never fades'); assert.deepEqual(ambient.children,[still]);
  page.run('document').createElement=live;
  // Bright parts are darkened one by one, so the text stays readable; dark ones keep their depth and colour.
  const dark=rgb=>[...stage().darken([...rgb,255])], level=([r,g,bb])=>(.213*(r/255)**2.2+.715*(g/255)**2.2+.072*(bb/255)**2.2)**(1/2.2);
  for(const rgb of [[255,255,255],[230,220,40],[0,255,255],[255,30,30]]) assert(level(dark(rgb))<=.325,'Dark enough: '+rgb);
  assert(level(dark([30,30,30]))>.09); assert(dark([20,40,200])[2]>120,'A strong blue keeps its colour');
  const spot=[...stage().darken([...[16,16,16,255],...[255,255,255,255]])]; assert(spot[0]>=12&&spot[4]<=83,'A white spot does not darken the rest');
  // This harness has no canvas: without canvas filters the picture is blurred and darkened by a CSS filter of its own.
  // In a browser it is drawn blurred into a canvas once (#491, tests/visual/frames.spec.mjs finds no CSS filter there).
  assert.equal(still.style.filter,'blur(28px) saturate(1.8) brightness(.32)','A cover that cannot be read is as dark as a white one needs');
  // The next track of an album has the same cover: it stays, and gives this track its colour too.
  still.dataset.color='hsl(330 45% 62%)'; const same=created.length; calm=false;
  page.run("cur.videoId='same-album'; fit()");
  assert.equal(created.length,same); assert.equal(accent(),'hsl(330 45% 62%)'); assert.equal(ambient.dataset.source,'cover');
  // No cover at all: the colour of the name, nothing loaded.
  const before=created.length;
  page.run("cur.videoId='bare'; cur.artwork_urls=[]; fit()");
  assert.equal(created.length,before,'A track without a cover loads nothing');
  assert.equal(ambient.dataset.cover,'none');
  assert.equal(accent(),stage().nameColor(b));
  // A colour read from a cover is kept for the track and handed to the next version of the block.
  const saved={covers:{bare:'hsl(200 60% 62%)'}};
  page.run(`blocks['track-stage'].dispose(); blocks['track-stage']=playerBlocks['track-stage'].mount(BLOCK_HOSTS['track-stage'](),${JSON.stringify(saved)}); blocks['track-stage'].render()`);
  assert.equal(accent(),'hsl(200 60% 62%)','A new version keeps the colours read from covers');
  assert.deepEqual(JSON.parse(page.run("JSON.stringify(blocks['track-stage'].state())")),saved);
  // No track on show: the background goes.
  page.run('(()=>{ const playing=cur; cur=null; fit(); cur=playing })()');
  assert.equal(row.dataset.ambient,undefined,'Without a track the card has no track background');
  page.run('document').createElement=realCreate;
}

// #500: the next track's video frames are made while the track before it plays, wait paused out of sight, and are
// moved into its screens at the change, so nothing boots then and its clip plays at once.
async function testNextTrackVideosWaitReady(){
  const page=gestureHarness(); await page.start();
  const window=page.run('globalThis'), doc=page.run('document'), find=id=>doc.getElementById(id), stage=find('track-screens');
  doc.body=doc.createElement('body');
  const media={a:{pending:[],clip:{id:'clipaaaaaa1',title:'A'},live:{id:'liveaaaaaa1',title:'A live'}},
    b:{pending:[],clip:{id:'clipbbbbbb1',title:'B'},live:{id:'livebbbbbb1',title:'B live'}},
    c:{pending:[],clip:{id:'clipcccccc1',title:'C'}}};
  const at={t:0,now:0,cur:{videoId:'a',title:'A',artists:'X'},next:{videoId:'b',title:'B',artists:'X'}};
  stage.getBoundingClientRect=()=>({width:1200,height:400});
  const host={$:find,cur:()=>at.cur,next:()=>at.next,now:()=>at.now,position:()=>at.t,playing:()=>true,reducedMotion:()=>false,
    api:async path=>media[new URLSearchParams(path.split('?')[1]).get('v')]};
  const proto=Object.getPrototypeOf(doc.createElement('div')), moves=[];
  window.Element={prototype:proto};
  proto.moveBefore=function(node,before){ moves.push(node); return this.insertBefore(node,before) };
  const sent=frame=>frame.contentWindow.said;
  const block=window.playerBlocks['track-screens'].mount(host,null);
  const holder=()=>doc.body.children.find(each=>each.className==='screen-warm');
  const waiting=()=>holder()?.children??[];
  try{
    await block.refresh(); block.render(); await block.refresh();   // the track on show, then the next one's media
    assert.equal(waiting().length,0,'Nothing waits before the track on show has played 4 s');
    at.t=5; at.now=5000; await block.refresh();
    assert.deepEqual(waiting().map(f=>f.getAttribute('src')),['http://localhost/video?v=clipbbbbbb1&start=0','http://localhost/video?v=livebbbbbb1&start=0'],
      'The next track\'s clip and live video wait, from their start');
    assert.deepEqual(waiting().map(f=>[f.style.width,f.style.height]),[['1280px','960px'],['1280px','960px']],
      'Each as large as a screen\'s player, so YouTube picks a sharp stream');
    for(const frame of waiting()) frame.contentWindow={said:[],postMessage(message){ this.said.push(message.video) }};
    const [clip,live]=waiting();
    block.heard({origin:'http://localhost',source:clip.contentWindow,data:{video:'ready'}});
    block.heard({origin:'http://localhost',source:live.contentWindow,data:{video:'playing'}});
    block.heard({origin:'http://localhost',source:clip.contentWindow,data:{video:'quality',quality:'hd720'}});
    assert.deepEqual([sent(clip),sent(live)],[['pause'],['pause']],'A waiting frame stays paused, also when YouTube starts it');
    await block.refresh();
    assert.equal(waiting().length,2,'Each is made once');

    // The change: the new track's screens take the waiting frames, moved, not made again.
    at.cur=at.next; at.next={videoId:'c',title:'C',artists:'X'}; at.t=0; at.now=6000;
    block.render(); block.tick();
    const screen=name=>stage.children.find(each=>each.dataset.screen===name);
    const frameOf=name=>JSON.stringify(screen(name).children.map(body=>body.children.filter(f=>f.tag==='iframe').length));
    assert.equal(moves.length,2,'Both frames moved into their screens');
    assert(screen('clip').children[0].children.includes(clip)&&screen('live').children[0].children.includes(live));
    assert.equal(frameOf('clip'),'[1,0]','No second frame was made for the clip');
    assert.equal(waiting().length,0);
    assert.deepEqual(sent(clip),['pause','play'],'Its track sounds: it plays');
    assert.equal(clip.getAttribute('title'),'Clip: B');

    // Once the next track is known, the frames of another one go, and a track that starts part way in gets none.
    at.t=5; at.now=11000; await block.refresh(); await block.refresh();
    assert.deepEqual(waiting().map(f=>f.getAttribute('src')),['http://localhost/video?v=clipcccccc1&start=0']);
    const [third]=waiting(); third.contentWindow={said:[],postMessage(){}};
    block.heard({origin:'http://localhost',source:third.contentWindow,data:{video:'error'}});
    assert.equal(waiting().length,0,'One YouTube cannot play goes');
    at.next={...at.next,start_fraction:.4}; await block.refresh();
    assert.equal(waiting().length,0,'A track that starts part way in: its clip would not match, nothing waits');
    // Without moveBefore a frame could not be moved without loading again: nothing is made ahead.
    delete proto.moveBefore; at.next={videoId:'c',title:'C',artists:'X'}; await block.refresh();
    assert.equal(waiting().length,0);
    block.dispose();
    assert.equal(holder(),undefined,'The holder goes with the block');
  }finally{ delete proto.moveBefore; delete window.Element }
}

// Issue #266: four media screens in the card, in fixed corners, one large at a time, switching with the song.
async function testTrackCardMediaScreens(){
  const page=gestureHarness(); await page.start();
  const window=page.run('globalThis'), find=id=>page.run('document').getElementById(id), stage=find('track-screens'), card=find('track-current');
  const line=(start,end,text,ru)=>({start,end,text,ru,words:text.split(' ').map((word,i,all)=>({text:word,start:start+(end-start)*i/all.length}))});
  const clip={id:'clipclip001',title:'A clip'}, live={id:'livelive001',title:'A concert'};
  const lyrics={timed:true,credit:'LRCLIB',lines:[line(2,6,'one two three','раз два три'),line(6,10,'four five','четыре пять'),line(61,70,'six seven','шесть семь')]};
  const genius={about:'About it',notes:[{fragment:'one two three',line:0,text:'Counting',ru:'Счёт'},{fragment:'six',line:2,text:'More',ru:'Дальше'}]};
  const all={pending:[],clip,live,lyrics,genius};
  const at={t:0,now:0,playing:true,still:false,cur:{videoId:'a',artists:'A & B',title:'T?',duration_s:200},next:{videoId:'b',title:'N'}};
  let asked=[], reply=()=>all, size={width:1200,height:400};
  stage.getBoundingClientRect=()=>size;
  const host={$:find,cur:()=>at.cur,next:()=>at.next,now:()=>at.now,position:()=>at.t,playing:()=>at.playing,
    reducedMotion:()=>at.still,api:async path=>{ asked.push(path); return reply(path) }};
  const images=[], doc=page.run('document'), create=doc.createElement;
  doc.createElement=function(tag,...rest){ const made=create.call(this,tag,...rest); if(tag==='img') images.push(made); return made };
  const block=window.playerBlocks['track-screens'].mount(host,null);
  const plain=value=>JSON.parse(JSON.stringify(value));
  const node=name=>stage.children.find(each=>each.dataset.screen===name);
  const inside=(from,name)=>[from,...from.children.flatMap(each=>inside(each,name))].filter(each=>each===from?each.className===name:true);

  // The worker is asked once for the track, with its name escaped, and the card shows what it found.
  await block.refresh();
  assert.deepEqual(asked,['/api/track-media?v=a&artist=A%20%26%20B&title=T%3F&duration=200']);
  assert.equal(card.dataset.screens,'');
  assert.deepEqual(stage.children.map(each=>each.dataset.screen),['clip','live','lyrics','genius']);
  await block.refresh(); assert.equal(asked.length,2,'The next track is asked about ahead'); assert.match(asked[1],/\?v=b&/);
  at.now=9000; await block.refresh(); assert.equal(asked.length,2,'Nothing is asked again when nothing is pending');

  // The song's position alone picks the large screen; a screen that is missing gives its turn to the next.
  const focus=(t,data)=>block.focusAt(t,data);
  assert.equal(focus(3,all),'lyrics'); assert.equal(focus(14,all),'genius','The note of the line just sung');
  assert.equal(focus(26,all),'clip','Nothing is sung there: a video'); assert.equal(focus(38,all),'live');
  assert.equal(focus(62,all),'lyrics'); assert.equal(focus(74,all),'genius','The next note, a slot after its line');
  assert.equal(focus(14,{...all,genius:null}),'clip');
  // A song sung throughout with a note on every line: words, note, words, video. Without notes the videos take turns.
  const sung=Array.from({length:24},(_,i)=>line(i*6,i*6+6,'la la','ля ля')), noted={about:'',notes:sung.map((l,i)=>({fragment:l.text,line:i,text:'n'}))};
  const busy={...all,lyrics:{timed:true,lines:sung},genius:noted};
  assert.deepEqual(plain(Array.from({length:8},(_,i)=>focus(i*12+1,busy))),['lyrics','genius','lyrics','clip','lyrics','genius','lyrics','live']);
  assert.deepEqual(plain(Array.from({length:4},(_,i)=>focus(i*12+1,{...busy,genius:null}))),['lyrics','clip','lyrics','live']);
  assert.deepEqual(plain(Array.from({length:8},(_,i)=>focus(i*12+1,{...busy,clip:null,live:null}))),['lyrics','genius','lyrics','lyrics','genius','lyrics','lyrics','genius'],'Without a video the notes keep coming');
  // Lyrics without times: every screen has its turn, and the notes go by the share of the song that has passed.
  const untimed={...busy,lyrics:{timed:false,lines:sung.map(l=>({text:l.text}))}};
  assert.deepEqual(plain(Array.from({length:4},(_,i)=>focus(i*12+1,untimed))),['clip','lyrics','live','genius']);
  assert.equal(block.noteAt(0,untimed).line,0); assert.equal(block.noteAt(100,untimed).line,12); assert.equal(block.noteAt(200,untimed).line,23);
  assert.equal(focus(30,{clip}),'clip'); assert.equal(focus(30,{}),null);
  assert.deepEqual(plain(block.present({clip:{id:'"><script>'},live:null,lyrics:{lines:[]},genius:{notes:[]}})),[],'Nothing usable: no screens');

  // Every screen keeps its corner, none overlap or leave the stage, and the large one is the largest text or video.
  for(const names of [['clip','live','lyrics','genius'],['clip','lyrics'],['live','lyrics'],['clip','live'],['lyrics','genius'],['clip','live','genius']])
    for(const large of names){
      const rects=plain(block.layout(names,large,1200,400)), list=Object.values(rects);
      assert.equal(list.length,names.length);
      list.forEach((a,i)=>{
        assert(a.w>0&&a.h>0&&a.x>=0&&a.y>=0&&a.x+a.w<=1201&&a.y+a.h<=401,names+' '+large);
        for(const b of list.slice(i+1)) assert(a.x+a.w<=b.x||b.x+b.w<=a.x||a.y+a.h<=b.y||b.y+b.h<=a.y,'Screens do not overlap: '+names+' '+large);
      });
      if(rects.clip&&rects.live) assert(rects.clip.x<rects.live.x);
      if(rects.clip&&rects.lyrics) assert(rects.clip.y<rects.lyrics.y);
    }
  assert.deepEqual(Object.keys(plain(block.layout(['clip','lyrics'],'lyrics',300,150))),['lyrics'],'A small card shows one screen');
  // #382: a tall stage (the docked playlist) stacks the screens in one column in their corners' order, the large one
  // half the height; those that would be too low go from the bottom, never the large one.
  const column=plain(block.layout(['genius','lyrics','live','clip'],'lyrics',376,780));
  assert.deepEqual(Object.keys(column),['clip','live','lyrics','genius']);
  assert(Object.values(column).every(r=>r.x===0&&r.w===376&&r.y+r.h<=780),'One full-width column inside the stage');
  assert(column.lyrics.h>2*column.clip.h&&column.lyrics.h>=380,'The large screen takes half the height');
  Object.values(column).reduce((y,r)=>{ assert(r.y>=y,'Screens do not overlap'); return r.y+r.h },0);
  const video=plain(block.layout(['clip','live','lyrics','genius'],'clip',376,780));
  assert.equal(video.clip.h,Math.round(376*9/16),'A large video is as tall as its 16:9 picture, not cut to a slice');
  assert(video.genius.y+video.genius.h<=780&&video.lyrics.h>video.clip.h/2);
  const short=plain(block.layout(['clip','live','lyrics','genius'],'genius',300,420));
  assert(short.genius&&Object.keys(short).length<4&&Object.values(short).every(r=>r.h>=90),'A shorter column keeps the large screen and drops the lowest others');

  // Lyrics: the word being sung, the Russian line under it, and the whole text beside it.
  at.t=4; block.tick();
  const words=()=>inside(node('lyrics'),'lyric-word');
  assert.equal(words().find(each=>each.dataset.now==='').textContent.trim(),'two');
  assert.equal(words().filter(each=>each.dataset.sung==='').length,1);
  assert.equal(inside(node('lyrics'),'lyric-ru')[0].textContent,'раз два три');
  assert.deepEqual(inside(node('lyrics'),'sheet-line').map(each=>each.textContent),['one two three','four five','six seven']);
  const moved=[], glides=[]; for(const name of ['clip','live','lyrics','genius']) node(name).animate=(frames,options)=>{ moved.push([name,options.duration]); const glide={}; glides.push(glide); return glide };
  at.t=38; block.tick();
  assert.equal(block.shownFocus(),'live');
  assert.deepEqual(moved,[['clip',600],['live',600],['lyrics',600],['genius',600]],'The screens glide to their new places');
  assert.equal(inside(node('lyrics'),'rsvp').length,1,'The small lyrics show one word');
  at.t=62; block.tick();
  assert.equal(node('genius').dataset.focus,'false');
  assert.equal(inside(node('genius'),'genius-note')[0].textContent,'Дальше','The note of the line being sung, in Russian, small as well');
  assert(Number(inside(node('genius'),'genius-note')[0].style.webkitLineClamp)>=1,'cut to whole lines');

  // No black bars (the owner 2026-12-31): the bars of a still are measured, and the rest covers the screen.
  const still=(w,h,l,r,t,b)=>Array.from({length:w*h},(_,i)=>{ const x=i%w,y=Math.floor(i/w),on=x>=l&&x<w-r&&y>=t&&y<h-b?200:5; return [on,on,on,255] }).flat();
  const barsOf=(...sides)=>plain(block.barsOf(still(80,60,...sides),80,60));
  assert.deepEqual(barsOf(10,10,6,6),{x:.125,y:.1}); assert.deepEqual(barsOf(0,0,0,0),{x:0,y:0});
  assert.deepEqual(barsOf(30,2,0,12),{x:.025,y:0},'Dark on one side only is the picture, not a bar');
  assert.equal(barsOf(80,0,0,0),null,'A black frame says nothing');
  const common=(...all)=>plain(block.commonBars(all));
  assert.deepEqual(common(null,{x:.2,y:.125},{x:0,y:.125}),{x:0,y:.131},'A bar is there in every frame');
  assert.deepEqual(common(null,null,null),{x:0,y:.125},'Unmeasured: a 16:9 video'); assert.deepEqual(common({x:.4,y:.45}),{x:0,y:.125},'A dark scene is not cut down to its one light');
  const shaped=(shape,...all)=>plain(block.commonBars(all,shape)), near=(got,x,y)=>assert(Math.abs(got.x-x)<.001&&Math.abs(got.y-y)<.001,JSON.stringify(got));
  near(shaped(9/16,{x:0,y:0}),.289,0);           // an upright video: blurred sides in its stills, black ones in the player
  near(shaped(16/9,{x:.14,y:.125}),.146,.131);   // a 4:3 clip inside a 16:9 video
  near(shaped(16/9,{x:.342,y:.125}),.348,.131);  // upright footage inside a 16:9 video
  near(shaped(4/3,null,null,null),0,0); near(shaped(16/9,null),0,.125);
  for(const bars of [{x:0,y:.125},{x:.14,y:.13},{x:0,y:0},{x:.29,y:0},{x:0,y:.22}]) for(const [w,h] of [[600,300],[300,90],[200,240],[1200,400]]){
    const box=plain(block.coverBox(bars,w,h));
    assert(box.x+box.w*bars.x<=0&&box.x+box.w*(1-bars.x)>=w&&box.y+box.h*bars.y<=0&&box.y+box.h*(1-bars.y)>=h,'covered: '+JSON.stringify([bars,w,h,box]));
    assert(Math.min(box.w*(1-2*bars.x)-w,box.h*(1-2*bars.y)-h)<=6,'no larger than needed');
  }

  // Nothing is drawn larger than its source (the owner 2026-12-31): how large a screen a picture can fill, at any density.
  for(const [bars,pixels,shape] of [[{x:0,y:.125},1280,4/3],[{x:.14,y:0},480,4/3],[{x:0,y:0},1280,16/9],[{x:.3,y:0},640,9/16]]) for(const density of [1,1.25,2]){
    const most=plain(block.largest(bars,pixels,shape,density));
    assert(block.coverBox(bars,most.w,most.h,shape).w*density<=pixels,JSON.stringify([bars,pixels,shape,density,most]));
    assert(most.w>pixels/density*(1-2*bars.x)-5,'and no smaller than needed');
  }
  const wide=(lines,bars,shape)=>Math.round(block.streamWidth(lines,bars,shape));
  assert.equal(wide(720,{x:0,y:.125}),1280); assert.equal(wide(720,{x:0,y:0},4/3),960); assert.equal(wide(480,{x:0,y:0}),640,'A 4:3 video of 480 lines');
  assert.equal(wide(1080,{x:0,y:.22},2.4),1920); assert.equal(wide(720,{x:.289,y:0},9/16),1707,'an upright one is fitted by its height');
  // A screen whose picture is too small gets smaller in its corner, and the others take the room.
  const four=['clip','live','lyrics','genius'], small={clip:{w:320,h:180},live:{w:300,h:200}};
  const less=plain(block.layout(four,'clip',1200,500,small)), only=(name,...rest)=>plain(block.layout([name],name,...rest,small))[name];
  assert.deepEqual([less.clip,less.live],[{x:0,y:0,w:320,h:180},{x:900,y:0,w:300,h:200}]);
  assert.equal(less.lyrics.y,206); assert.equal(less.lyrics.y+less.lyrics.h,500,'the text takes the height that is left');
  const one=plain(block.layout(four,'live',1200,500,{clip:{w:200,h:900}}));
  assert.equal(one.live.w,1200-6-200,'and the other video the width'); assert.equal(one.live.x,206);
  assert.deepEqual(only('live',1200,400),{x:900,y:0,w:300,h:200}); assert.deepEqual(only('clip',300,150),{x:0,y:0,w:300,h:150});
  const stack=Object.values(plain(block.layout(four,'clip',376,780,{clip:{w:200,h:112}})));
  assert.deepEqual([stack[0].w,stack[0].h],[200,112]); stack.reduce((y,r)=>{ assert(r.y>=y); return r.y+r.h },0);
  assert(stack.at(-1).y+stack.at(-1).h<=780&&stack.at(-1).y+stack.at(-1).h>770);

  // Videos: a frame from localhost, told to play only while the song is heard, shown once it plays, dropped on error.
  const frame=inside(node('clip'),'screen-frame')[0];
  assert.match(frame.getAttribute('src'),/^http:\/\/localhost(:\d+)?\/video\?v=clipclip001&start=\d+$/);
  assert.equal(block.embedUrl('bad id',0),null);
  const sent=[]; frame.contentWindow={postMessage:(data,origin)=>sent.push([data.video,origin])};
  const origin=new URL(frame.getAttribute('src')).origin, say=(video,from=origin,source=frame.contentWindow)=>block.heard({origin:from,source,data:{video}});
  say('ready'); block.tick(); at.playing=false; block.tick(); block.tick();
  assert.deepEqual(sent,[['play',origin],['pause',origin]],'The video follows the song');
  say('playing','https://evil.example'); say('playing',origin,{}); assert.equal(node('clip').dataset.playing,undefined,'Only our own frame is heard');
  const sharp=(quality,source=frame.contentWindow)=>block.heard({origin,source,data:{video:'quality',quality}});
  say('playing'); sharp('hd1080'); sharp('toString'); block.tick(); assert.equal(node('clip').dataset.playing,undefined,'It waits until its bars are measured');
  at.now+=5001; block.tick(); assert.equal(node('clip').dataset.playing,undefined,'nor is it shown during a glide');
  for(const glide of glides) glide.onfinish(); block.tick(); assert.equal(node('clip').dataset.playing,'','but not for stills that never come');
  say('error'); at.t=90; block.tick();
  assert.equal(inside(node('clip'),'screen-frame').length,0);
  // The sharpest still there is: YouTube answers with a grey 120 px picture for one that does not exist.
  assert.equal(inside(node('clip'),'screen-poster').length,0,'No still before one has come');
  const stills=images.filter(each=>/clipclip001\/(maxres|sd|hq)default/.test(each.getAttribute('src')));
  assert.deepEqual(stills.map(each=>each.getAttribute('src')),['https://i.ytimg.com/vi/clipclip001/maxresdefault.jpg']);
  const arrive=(image,w,h)=>{ image.naturalWidth=w; image.naturalHeight=h; image.onload() };
  arrive(stills[0],120,90); arrive(images.at(-1),120,90);
  assert.match(images.at(-1).getAttribute('src'),/sddefault/,'maxresdefault, then the frame oar1, then sddefault');
  arrive(images.at(-1),640,480);
  assert.equal(inside(node('clip'),'screen-poster')[0],images.at(-1),'A video that cannot play leaves its still picture');

  // The worker finds the parts one by one: a video already on show plays on, the other screens join it.
  at.next=null; at.t=26; at.cur={videoId:'parts',title:'S'}; reply=()=>({pending:['genius'],clip,live:null,lyrics,genius:null});
  await block.refresh(); const playing=inside(node('clip'),'screen-frame')[0], words1=node('lyrics').children[0].children[0]; assert(playing);
  at.now+=3000; await block.refresh();
  assert.equal(inside(node('clip'),'screen-frame')[0],playing); assert.equal(node('lyrics').children[0].children[0],words1,'The same answer changes nothing');
  at.now+=3000; reply=()=>all; await block.refresh();
  assert.deepEqual(stage.children.map(each=>each.dataset.screen).sort(),['clip','genius','live','lyrics']);
  assert.equal(inside(node('clip'),'screen-frame')[0],playing,'The clip is not loaded again');
  at.now+=3000; at.cur={videoId:'parts2',title:'S'}; reply=()=>({...all,pending:['live']}); await block.refresh();
  assert.notEqual(inside(node('clip'),'screen-frame')[0],playing,'Another track starts anew');
  at.now+=3000; reply=()=>({...all,clip:{id:'clipclip002',title:'Another'},live:null}); await block.refresh();
  assert.match(inside(node('clip'),'screen-frame')[0].getAttribute('src'),/clipclip002/); assert.equal(node('live'),undefined);

  // One screen in a small card: the video that makes room is stopped, not left loaded out of sight.
  size={width:300,height:150}; block.render(); const alone=stage.children[0], src=inside(alone,'screen-frame')[0]; assert.equal(alone.dataset.screen,'clip'); assert(src);
  alone.dataset.playing=''; at.t=3; block.tick();
  assert.deepEqual(stage.children.map(each=>each.dataset.screen),['lyrics']);
  assert.equal(inside(alone,'screen-frame').length,0); assert.equal(alone.dataset.playing,undefined);
  // A picture that would leave most of that one room empty gives it to a text.
  size={width:1200,height:150}; at.t=26; at.now+=3000; at.cur={videoId:'poor',title:'S'}; reply=()=>({...all,clip:{id:'clipclip009',title:'Old'},live:null}); await block.refresh();
  assert.deepEqual(stage.children.map(each=>each.dataset.screen),['clip']);
  arrive(images.findLast(each=>/clipclip009\/maxres/.test(each.getAttribute('src'))),320,240);
  assert.deepEqual(stage.children.map(each=>each.dataset.screen),['lyrics']);
  size={width:1200,height:400};

  // A hidden window loads no video and pauses the ones it has.
  const visible=page.run('document').visibilityState; page.run('document').visibilityState='hidden';
  at.now+=3000; at.cur={videoId:'hidden',title:'S'}; reply=()=>all; await block.refresh(); assert.equal(inside(stage,'screen-frame').length,0);
  page.run('document').visibilityState=visible;

  // Less motion: one screen stays large and no video is loaded.
  at.still=true; at.cur={videoId:'still',title:'S'}; await block.refresh();
  const kept=[3,14,62].map(t=>{ at.t=t; block.tick(); return block.shownFocus() });
  assert.deepEqual(kept,['lyrics','lyrics','lyrics']); assert.equal(inside(stage,'screen-frame').length,0);

  // While the worker still looks, it is asked every 3 s; without the route, once a minute.
  asked=[]; at.next=null; at.cur={videoId:'slow',title:'S'}; reply=()=>({pending:['clip'],clip:null,live:null,lyrics:null,genius:null});
  await block.refresh(); await block.refresh(); assert.equal(asked.length,1);
  assert.equal(card.dataset.screens,undefined,'Nothing found yet: the card keeps its cover');
  at.now+=3000; await block.refresh(); assert.equal(asked.length,2);
  asked=[]; at.cur={videoId:'old',title:'S'}; reply=()=>{ throw new Error('HTTP 404') };
  await block.refresh(); at.now+=30000; await block.refresh(); assert.equal(asked.length,1,'An older worker is left alone for a minute');
  at.now+=31000; await block.refresh(); assert.equal(asked.length,2);

  // Too little room, or no track: the screens go.
  reply=()=>all; at.still=false; at.now+=61000; at.cur={videoId:'a2',title:'T'}; await block.refresh(); assert.equal(stage.children.length,4);
  size={width:380,height:60}; block.render(); assert.equal(stage.children.length,0); assert.equal(card.dataset.screens,undefined);
  size={width:1200,height:400}; block.render(); assert.equal(stage.children.length,4);
  // One question at a time: while the worker is slow, nothing else is asked, whatever track comes.
  let slow; asked=[]; at.cur={videoId:'slow1',title:'T'}; reply=()=>new Promise(resolve=>{ slow=resolve }); const waiting=block.refresh();
  at.now+=9000; block.refresh(); at.cur={videoId:'slow2',title:'T'}; block.refresh(); assert.equal(asked.length,1);
  slow(all); await waiting; reply=()=>all; await block.refresh(); assert.equal(asked.length,2);

  // A newer version of the block took over while the worker was asked: the late answer is not drawn by the old one.
  let answer; at.cur={videoId:'late',title:'T'}; reply=()=>new Promise(resolve=>{ answer=resolve });
  const late=block.refresh(); block.dispose(); answer(all); await late; assert.equal(stage.children.length,0);
  block.remounted(); at.now+=3000; reply=()=>all; await block.refresh(); assert.equal(stage.children.length,4,'A version that is put back draws again');
  at.cur=null; block.render(); assert.equal(stage.children.length,0);
  block.dispose(); delete stage.getBoundingClientRect;
}

// Issue #141: a block reads the page only through its host. After an in-place update the newer page code runs inside
// new Function(), so its state no longer has global names, and a block that names page state reads the state of the
// first page code that ran in the window. Here every block is mounted in a world with the page's browser objects and
// none of its names, as the newer page's blocks effectively are.
async function testBlocksReadThePageThroughTheirHost(){
  const page=gestureHarness('?dev'); await page.start();   // ?dev: the selection lab draws too
  page.run("cur.bet_score=-.4; selection={selection_trust:20,selection_depth:1}");
  const window=page.run('globalThis'), browser=['console','URL','performance','location','navigator','document',
    'addEventListener','setInterval','requestAnimationFrame','setTimeout','clearTimeout','Audio','fetch',
    'innerWidth','innerHeight','screen','devicePixelRatio'];
  const blocks=page.run('blocks');
  for(const [name,source] of Object.entries(blockSources)){
    const bare=vm.createContext(Object.fromEntries(browser.map(key=>[key,window[key]]))); bare.window=bare;
    const module=vm.runInContext('(function(){\'use strict\';'+source.replace(/^export /gm,'')+'\n;return {mount}})()',bare);
    const saved=blocks[name]?.state?.(); blocks[name]?.dispose?.();
    blocks[name]=module.mount(page.run(`BLOCK_HOSTS[${JSON.stringify(name)}]()`),saved);
  }
  // The page logs a block's error instead of throwing it (issue #168), so the log is checked too.
  page.run('showQueue=savedQueueView; var drawErrors=[]; console={...console,error:(...a)=>drawErrors.push(a.map(String).join(" "))}');
  // Every way the page draws a block: the queue view on the timeline, zoomed, as a list and with no track; the usage
  // rows' render functions themselves (their refresh swallows errors); the algorithm panel's refresh.
  const draws=['showQueue()','fit()','updateTransport()','renderChart()','zoomTimeline(1)','zoomTimeline(-1)',
    'document.documentElement.clientWidth=600; listMode=true; fit(); updateTransport(); document.documentElement.clientWidth=1200; fit()',
    '(()=>{ const playing=cur; cur=null; fit(); updateTransport(); cur=playing; fit() })()',
    "renderResources({cpu_percent:1,cpu_peak:2,ram_mib:3,manual_switches_per_minute:0})",
    "renderJevUsage({input_tokens:1,last_minute_input_tokens:0,pending_requests:0})",
    "renderCodexUsage({input_tokens:1,output_tokens:1,runs:1,cached_input_tokens:0,usage_unknown:0})",
    "renderDriveTracks(3,null); renderFfmpeg({state:'missing'}); blocks['usage-rows'].render()"];
  for(const draw of draws){
    assert.doesNotThrow(()=>{ page.run(draw); page.flushFrames() },'The blocks draw from their host alone: '+draw);
    assert.deepEqual(JSON.parse(page.run('JSON.stringify(drawErrors.splice(0))')),[],'The blocks draw from their host alone: '+draw);
  }
  await assert.doesNotReject(()=>page.run("blocks['algo-panel'].refresh()"),'The algorithm panel refreshes from its host alone');
  assert(page.dom.get('track-current-stake').textContent.includes('Ставка 30'),'The card of the current track describes it');
  assert(page.dom.get('selection-work').innerHTML.includes('Bet:'),'The selection lab drew the current track');
}
// Issue #372: a frame the page asked for before its code was replaced in place still runs after the swap (the host
// retires timers and listeners, not animation frames). The replaced generation's $() answers every id with the same
// stand-in node, so the queue view must not try to put that node inside itself: it draws nowhere and logs no error.
async function testReplacedGenerationDrawsNowhere(){
  const page=gestureHarness(); await page.start();
  page.run('var blockErrors=[]; console={...console,error:(...a)=>blockErrors.push(String(a[0]))}');
  // As in Chromium, earlier retired draws can leave nodes inside the stand-in: give it the card's .track-info, so a
  // draw that carries on reaches the cover's move (placeCurrentMedia) and puts the stand-in inside its own child.
  page.run("LIVE.alive=()=>false; var stand=$('track-current'), info=document.createElement('div'); stand.appendChild(info);"+
    "info.querySelector=()=>null; stand.querySelector=s=>s==='.track-info'?info:null; fit()");
  assert.deepEqual(JSON.parse(page.run('JSON.stringify(blockErrors)')),[],'A replaced page draws nowhere and logs no error');
  assert.equal(page.run("$('track-list')===$('track-current')"),true,'(every id gives the same stand-in node)');
}
// Issue #168: a block whose code throws (a defect in ui/*.js reaches open windows without a reload) stays inside its
// part of the window. The error is logged; play(), the pause and the refill around it carry on; and a new version that
// throws while it draws leaves the previous version in place.
async function testBrokenBlockKeepsTheMusic(){
  const watch=page=>page.run('var blockErrors=[]; console={...console,error:(...a)=>blockErrors.push(String(a[0]))}');
  const logged=page=>JSON.parse(page.run('JSON.stringify(blockErrors.splice(0))'));
  const breakChart="blocks['queue-view'].updateChartProgress=()=>{ throw new Error('defect in the queue view') }";

  const page=gestureHarness(); watch(page);
  page.run('Audio.prototype.play=()=>Promise.resolve(); '+breakChart);   // the file loads, its sound has not started
  await assert.doesNotReject(()=>page.run('play()'),'play() carries on past the broken block');
  await settle();
  assert.equal(page.run('cur.videoId'),'a');
  assert.equal(page.run("calls.filter(x=>x.url.startsWith('/api/next')).length"),1,'play() asks for the refill');
  page.tick(1500);
  assert.equal(page.dom.get('status').textContent,'Жду звук…','and says that it waits for the sound');
  assert(logged(page).includes('UI block queue-view failed in updateChartProgress'),'The error is logged');

  const paused=gestureHarness(); watch(paused); await paused.start();
  paused.run(breakChart+"; blocks['algo-panel'].recheckSoon=()=>{ throw new Error('defect in the algorithm panel') }; like()");
  assert(paused.run("calls.some(x=>x.url==='/api/rate')"),'A like is sent past the broken block');
  paused.run('q=[]; exploration=null; refill=()=>new Promise(()=>{}); nextTrack(\'early\')'); paused.tick(500);
  assert.doesNotThrow(()=>paused.run('emergencyPause()'),'The pause key works past the broken block');
  assert.deepEqual([paused.dom.get('status').textContent,paused.dom.get('startbtn').hidden],
    ['Экстренная пауза · Можно продолжить',false],'The pause shows Resume');
  const errors=logged(paused);
  assert(['UI block algo-panel failed in recheckSoon','UI block queue-view failed in updateChartProgress'].every(e=>errors.includes(e)),
    'Both errors are logged');

  const swapped=gestureHarness(); watch(swapped); await swapped.start();
  swapped.run(`showQueue=savedQueueView; fit(); var previous=blocks['queue-view'];
    mountBlock('queue-view',{mount:host=>({...playerBlocks['queue-view'].mount(host),renderChart(){ throw new Error('defect in the new version') }})})`);
  assert.equal(swapped.run("blocks['queue-view']===previous"),true,'A new version that throws while it draws: the previous one stays');
  assert.deepEqual(logged(swapped),['UI block queue-view failed to mount']);
  assert.equal(swapped.run("chartNodes.has('q:q-a')"),true,'and draws the queue again');
  swapped.run('fit(); updateTransport()');
  assert.deepEqual(logged(swapped),[],'The page draws with the previous version');
  swapped.run(`var panel=blocks['algo-panel'];
    mountBlock('algo-panel',{mount:(host,saved)=>({...playerBlocks['algo-panel'].mount(host,saved),render(){ throw new Error('defect') }})})`);
  assert.equal(swapped.run("blocks['algo-panel']===panel"),true,'A block whose render() throws keeps its previous version too');
  swapped.run("delete blocks['selection-lab']; mountBlock('selection-lab',{mount:()=>({render(){ throw new Error('defect') }})})");
  assert.equal(swapped.run("'selection-lab' in blocks"),false,'With no previous version the part stays empty');
}
async function testBetGraphWithAnEmptyQueue(){
  const empty=gestureHarness(); await empty.start();
  empty.run('q=[]; cur.bet_score=-.4; selection={selection_trust:20,selection_depth:1}; fit(); updateTransport()');
  assert.equal(empty.dom.get('buffer').textContent,'Сейчас играет');
  assert.equal(empty.dom.get('title').textContent,'Song a');
  assert.equal(empty.dom.get('elapsed').textContent,'0:20');
  assert.equal(empty.dom.get('progress-fill').style.width,'20.000%','Top progress bar matches current playback percentage');
  assert.equal(empty.dom.get('playback-bar').getAttribute('aria-valuenow'),'20');
  assert(empty.dom.get('track-current-stake').textContent.includes('Ставка 30'));
  assert.equal(empty.dom.get('bet-bars').children.length,1);
  assert.equal(empty.dom.get('track-list').children.length,1);
  assert.equal(Number(empty.run("chartNodes.get('q:q-a').bar.getAttribute('height')")),empty.run('chartTimeline.baseline'));
  // #501: in the same session the record (30) stays the top, so a bet of 0 is the 2 px floor, not a full bar.
  empty.run('cur.bet_score=-1; fit()');
  assert.equal(Number(empty.run("chartNodes.get('q:q-a').bar.getAttribute('height')")),2);
  assert.equal(empty.dom.get('bet-max').textContent,'30');
  assert.equal(empty.run("chartNodes.get('q:q-a').value.textContent"),'0');
  empty.run('cur.bet_score=-.4; fit()');
  assert.equal(empty.run("chartNodes.get('q:q-a').value.textContent"),'30');
  assert.deepEqual(['bet-max','bet-min'].map(id=>empty.dom.get(id).textContent),['30','0']);
  empty.run('q=[tracks[1]]; selection={selection_trust:0,selection_depth:1,selection_metrics:{}}; fit()');
  assert.equal(empty.dom.get('bet-bars').children.length,1);
  assert.equal(empty.run('q.length'),1,'An empty visible queue does not remove a prepared track');
  empty.run('cur=null; q=[]; fit()');
  assert.equal(empty.dom.get('bet-bars').children.length,0);
  assert.equal(empty.dom.get('bet-segments').children.length,0);
  assert.equal(empty.dom.get('track-current').dataset.key,'');
  assert.equal(empty.dom.get('track-current').style.height,'64px','With no track the card keeps room for its title and its status line');
  // #385: alone, the no-track card fills the room of the cards; once a queued card is drawn it keeps its small size.
  assert.equal(empty.dom.get('track-current').dataset.alone,'true');
  empty.run('selection={single_next:true,selection_trust:70,selection_depth:1,selection_metrics:{}}; q=[tracks[1]]; fit()');
  assert.equal(empty.run('cur'),null);
  assert.equal(empty.dom.get('bet-bars').children.length,1);
  assert.equal(empty.dom.get('track-current').dataset.alone,'false','A queued card is never drawn under the large no-track card');
}

async function testShortSuccessorStartsAtFullWidth(firstDuration=100,nextDuration=12){
  const view=gestureHarness(); await view.start();
  view.run(`
    selection={single_next:true,selection_trust:70,selection_depth:1,selection_metrics:{}};
    appendQueue(tracks.slice(1));
    exploration=[{...tracks[2],queue_id:-3,exploratory:false}]; primeQueue();
    B.local.files.get('a').duration=${firstDuration};
    B.local.files.get('b').duration=${nextDuration}; X.seek(0); fit();
    const width=id=>Number(chartNodes.get('q:q-'+id).segment.getAttribute('width'));
    const plot=chartTimeline.right-chartTimeline.left;
  `);
  assert.equal(view.run('q.length'),1);
  assert.equal(view.run("width('a')"),view.run('plot'));
  view.run(`X.seek(${firstDuration/2}); X.audio.listeners.timeupdate()`);
  assert.equal(view.run("width('b')"),view.run('plot/2'));
  view.run(`X.seek(${firstDuration}); X.audio.listeners.timeupdate()`);
  assert.equal(view.run("width('b')"),view.run('plot'));
  view.run("calls=[]; altx(); fit()");
  assert.equal(view.run('X.dur()'),nextDuration);
  assert.equal(view.run('calls.length'),0,'A manual switch and its new up-next track do not wait for the server');
  assert.equal(view.run('visibleQueue()[0].videoId'),'c','A replacement is chosen from ready files before the next request resolves');
  assert.equal(view.run("width('b')"),view.run('plot'),'The next short track starts full width even with another track known');
  assert.equal(view.run("Number(chartNodes.get('q:-3').segment.getAttribute('width'))"),0);
}

async function testCurrentInfoStaysInsideItsBetColumn(){
  const view=gestureHarness(); await view.start();
  view.run(`
    selection={single_next:true,selection_trust:70,selection_depth:1,selection_metrics:{}};
    cur.bet_score=-.9; tracks[1].bet_score=.9; appendQueue([tracks[1]]); fit();
  `);
  assert.equal(view.dom.get('track-current').hidden,true,
    'A two-pixel low-bet column cannot pin a 144-pixel metadata panel above itself');
  view.run('cur.bet_score=.9; tracks[1].bet_score=-.9; fit()');
  assert.equal(view.dom.get('track-current').hidden,false);
  assert(view.run("choiceReasons({bet_contributions:{experience:.02,session_mood:.4,jev:.1}})")
    .startsWith('Настроение сессии ↑'), 'The strongest recorded mood contribution survives compact clipping');
  view.run('X.seek(99); fit()');
  assert.equal(view.dom.get('track-current').hidden,true,'Final-second metadata must leave with the column');
}

// Issue #103: the browser opens at most six connections to the worker, and every unanswered /api/ui-blocks check holds
// one (it is sent with cache:'no-store', so the browser does not hold identical requests back). While the worker is
// slow the 2 s timer must not pile them up: a tick while a check is pending sends nothing, the next tick after the
// answer (or a failure) asks again, and a block change the dev server pushes meanwhile is checked once the answer is in.
async function testOneBlocksCheckAtATime(){
  const page=gestureHarness();
  page.run(`
    for(const name of Object.keys(BLOCK_HOSTS)) blockVersions[name]='v1';   // what is mounted is current: nothing loads
    var blockAsks=[];
    fetch=(url,options)=>url==='/api/ui-blocks'?new Promise((resolve,reject)=>blockAsks.push({options,resolve,reject}))
                                                :new Promise(()=>{});
  `);
  const asks=()=>page.run('blockAsks.length');
  const answer=i=>page.run(`blockAsks[${i}].resolve({ok:true,json:async()=>({...blockVersions})})`);
  const drain=async()=>{ for(let i=0;i<4;i++) await settle() };
  for(let i=0;i<3;i++){ page.run('checkBlocks()'); await drain() }   // three ticks of the timer, the worker silent
  assert.equal(asks(),1,'A tick while /api/ui-blocks is pending sends no second request');
  assert.equal(page.run('blockAsks[0].options.cache'),'no-store');
  answer(0); await drain();
  assert.equal(asks(),1,'A skipped tick is not sent later either');
  page.run('checkBlocks()'); await drain();
  assert.equal(asks(),2,'The tick after the answer asks again');
  page.run("blockAsks[1].reject(new TypeError('Failed to fetch'))"); await drain();
  page.run('checkBlocks()'); await drain();
  assert.equal(asks(),3,'A failed request frees the next tick too');
  page.run('checkBlocks(true); checkBlocks(true); checkBlocks()'); await drain();
  assert.equal(asks(),3,'A pushed change while a check is pending waits for its answer');
  answer(2); await drain();
  assert.equal(asks(),4,'and is then checked once more');
  answer(3); await drain();
  assert.equal(asks(),4,'once only');
  assert.equal(page.run("Object.keys(BLOCK_HOSTS).every(name=>blocks[name]&&blockVersions[name]==='v1')"),true,
    'The mounted blocks stay as they are');
}

// Issue #364: the window's reads (the blocks' refreshes, the blocks check, the dev panel) take turns on one of the
// browser's six connections to the worker, so the long polls, /api/next, the event chain and the audio keep theirs.
async function testWindowReadsTakeTurns(){
  const page=gestureHarness('?dev',null,{AbortController});
  page.run(`
    for(const name of Object.keys(BLOCK_HOSTS)) blockVersions[name]='v1';
    var asks=[];
    const ask=(url,body,signal,wrap)=>new Promise((resolve,reject)=>{ const a={url,body,done:false,aborted:false};
      a.answer=v=>{ a.done=true; resolve(wrap(v)) }; a.fail=()=>{ a.done=true; reject(new Error('HTTP 503')) };
      signal?.addEventListener('abort',()=>{ a.done=a.aborted=true; reject(new Error('aborted')) }); asks.push(a) });
    api=(url,body,signal)=>ask(url,body,signal,v=>v);
    fetch=(url,options)=>ask(url,options?.body,options?.signal,v=>({ok:true,json:async()=>v}));
  `);
  const open=()=>JSON.parse(page.run('JSON.stringify(asks.filter(a=>!a.done).map(a=>a.url))'));
  const settleAll=async()=>{ for(let i=0;i<4;i++) await settle() };
  const answer=async(url,how='answer({...blockVersions})')=>{ page.run(`asks.find(a=>!a.done&&a.url.startsWith(${JSON.stringify(url)})).${how}`); await settleAll() };
  page.run(`BLOCK_HOSTS['algo-panel']().api('/api/stats'); BLOCK_HOSTS['usage-rows']().api('/api/jev-usage').catch(()=>{});
    BLOCK_HOSTS['track-screens']().api('/api/track-media?v=b').catch(()=>{}); checkBlocks(); cur=tracks[0]; W=null; savedRefresh()`); await settleAll();
  assert.deepEqual(open(),['/api/stats'],'The window\'s reads go one at a time');
  page.run("BLOCK_HOSTS['track-screens']().api('/api/track-media?v=a&artist=Artist&title=Song%20a')"); await settleAll();
  await answer('/api/stats');
  assert.deepEqual(open(),['/api/track-media?v=a&artist=Artist&title=Song%20a'],'The media of the track on show goes first');
  await answer('/api/track-media?v=a');
  assert.deepEqual(open(),['/api/jev-usage'],'then the others, in the order asked');
  page.run("BLOCK_HOSTS['usage-rows']().api('/api/ffmpeg',{action:'install'}); q=[]; exploration=null; refill()"); await settleAll();
  assert(open().includes('/api/ffmpeg'),'A request that sends does not wait for its turn');
  assert(open().some(u=>u.startsWith('/api/next')),'nor does the queue: /api/next goes at once');
  await answer('/api/jev-usage','fail()');
  assert(open().includes('/api/track-media?v=b'),'A failed read gives the turn on');
  page.tick(20000); await settleAll();
  assert.equal(page.run("asks.find(a=>a.url==='/api/track-media?v=b').aborted"),true,'A read that hangs is aborted after 20 s');
  assert(open().includes('/api/ui-blocks'),'and the next read goes');
  assert(!open().some(u=>u.startsWith('/api/track?')),'only one');
  await answer('/api/ui-blocks');
  assert(open().some(u=>u.startsWith('/api/track?')),'The dev panel\'s read comes in its turn');
  page.run("$('dev').open=true; refreshResources(); refreshResources(); refreshResources()"); await settleAll();
  assert.equal(page.run("asks.filter(a=>a.url==='/api/resources').length"),0,'The resources read waits for its turn');
  await answer('/api/track?');
  assert.equal(page.run("asks.filter(a=>a.url==='/api/resources').length"),1);
  await answer('/api/resources');
  assert.equal(page.run("asks.filter(a=>a.url==='/api/resources').length"),1,'Ticks while a read was open or queued added none');
  await answer('/api/downloads');   // the dev panel's second read
  page.run("BLOCK_HOSTS['algo-panel']().api('/api/stats'); BLOCK_HOSTS['usage-rows']().api('/api/jev-usage')"); await settleAll();
  page.run("BLOCK_HOSTS['track-screens']().api('/api/track-media?v=a&artist=Artist&title=Song%20a')"); await settleAll();
  await answer('/api/stats');
  assert.deepEqual(open().filter(u=>!u.startsWith('/api/next')&&u!=='/api/ffmpeg'),['/api/jev-usage'],
    'A later read for the same track (lyrics still being looked up) waits its turn');
}

// Issue #101: the worker writes one "first sound N ms after the page opened" line per page (POST /api/startup). A page
// whose code is replaced in place is still the same page: the newer generation takes the flag over, and its next track
// start sends no second line, which would carry the whole age of the page.
async function testReplacedPageLogsFirstSoundOnce(){
  const startups=page=>JSON.parse(page.run("JSON.stringify(calls.filter(c=>c.url==='/api/startup').map(c=>c.body.videoId))"));
  // The newer generation runs for a few seconds, then the track ends by itself and it plays the next one.
  async function replaced(handed){
    const page=gestureHarness('',handed);
    page.run(`
      q=[...LIVE.prev.q];   // the harness gave this generation its own fixture queue
      // The command poll waits for a command, as the worker's does, instead of spinning on an answer that comes at once.
      api=(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/cmd')?new Promise(()=>{}):Promise.resolve([]) };
    `);
    page.tick(3000);
    page.run('X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
    assert.equal(page.run("cur.videoId+' '+started"),'b true','The newer generation plays the next track');
    return page;
  }
  const older=gestureHarness();
  await older.run('play()'); await settle(); older.tick(3000);   // start() would clear the calls
  assert.deepEqual(startups(older),['a'],'The first track start logs the first sound');
  const handed=older.run('LIVE.handover()');
  assert.equal(handed.firstSoundLogged,true,'The handover says the first sound is logged');
  assert.deepEqual(startups(await replaced(handed)),[],'The newer generation logs no second first sound for the same page');

  // A page from before this change hands no flag over: the newer generation takes that as not logged yet.
  const unflagged=gestureHarness();
  await unflagged.run('play()'); await settle(); unflagged.tick(3000);
  const unflaggedState=unflagged.run('LIVE.handover()'); delete unflaggedState.firstSoundLogged;
  assert.deepEqual(startups(await replaced(unflaggedState)),['b'],'Without the flag the newer generation logs its first track start');
}

// Issue #287: every track start, not only the first one, sends one record of the silence before it: a beacon to
// /api/start-timing, never an api() call or a link of the event chain. It says where the time went.
// Issue #371: a track that had sounded and then stood still waiting for its audio leaves one stall record, sent the
// way start records go (the worker writes it as one "player: stall" line next to them). Seeks and short waits do not.
// Issue #445: a quick second tap of the skip key restores the track left, judged by when the keys were pressed. A busy
// worker that hands two presses 0.8 s apart to the page back to back must not undo the listener's skip, and a command
// the worker stamped without a press time (an older keys.py) is a skip. Every skip key command leaves a key record.
async function testSkipKeyJudgedByPressTimes(){
  const watch=p=>p.run(`var keys=[], beacon=navigator.sendBeacon;
    navigator.sendBeacon=(url,body)=>{ const b=JSON.parse(body); if(url==='/api/start-timing'&&b.kind==='key') keys.push(b); return beacon(url,body) }`);
  const keys=p=>JSON.parse(p.run('JSON.stringify(keys)'));

  const late=gestureHarness(); await late.start(); watch(late);
  late.run("command({cmd:'altx',at:1000,got:3600})");
  assert.equal(late.run('cur.videoId'),'b');
  late.tick(10);
  late.run("command({cmd:'altx',at:1800,got:3610})");
  assert.notEqual(late.run('cur.videoId'),'a','Presses 0.8 s apart that arrive together are never an undo');
  assert.equal(late.run('cur.videoId'),'c','The later press is a skip of its own once the first committed');
  assert.deepEqual(keys(late).map(k=>k.did),['skip','skip']);
  assert.equal(keys(late)[0].at,1000); assert.equal(keys(late)[0].got,3600); assert.equal(keys(late)[1].gap_ms,800);
  assert.equal(typeof keys(late)[0].page,'number');

  // The keys send each press on its own thread: the later press may reach the page first.
  const swapped=gestureHarness(); await swapped.start(); watch(swapped);
  swapped.run("command({cmd:'altx',at:1800,got:3600})"); swapped.tick(10);
  swapped.run("command({cmd:'altx',at:1000,got:3610})");
  assert.notEqual(swapped.run('cur.videoId'),'a','An earlier press that arrives second is no undo either');
  assert.equal(keys(swapped)[1].gap_ms,-800);

  const quick=gestureHarness(); await quick.start(); watch(quick);
  quick.run("command({cmd:'altx',at:1000,got:1010})"); quick.tick(100);
  quick.run("command({cmd:'altx',at:1120,got:1130})");
  assert.equal(quick.run('cur.videoId'),'a','Two presses 120 ms apart restore the track left');
  assert.deepEqual(keys(quick).map(k=>k.did),['skip','restore']);

  const older=gestureHarness(); await older.start(); watch(older);
  older.run("command({cmd:'altx',got:1010})"); older.tick(50);
  older.run("command({cmd:'altx',got:1060})");
  assert.notEqual(older.run('cur.videoId'),'a','A stamped command without a press time is a skip, never an undo');

  const paused=gestureHarness(); await paused.start(); watch(paused);
  paused.run("emergencyPause(); command({cmd:'altx',at:5,got:6})");
  assert.deepEqual(keys(paused).map(k=>k.did),['paused']);
}
// Issue #540: the exe hands the skip key's command straight to the page as a web message, so a worker busy with a
// selection (1-2.4 s in the live log) never holds a skip back. The same press still comes through the worker, and the
// copy that comes second is dropped by its press time: one press is one skip, a quick second tap still restores, and
// a window whose music does not sound leaves the press to the worker.
// #544: the skip key held with the window open skims; a hidden window pauses; the release stays on what sounds.
async function testSkimWhileTheSkipKeyIsHeld(){
  const harness=async(globals={})=>{
    const p=gestureHarness('',null,globals);
    await p.start();
    p.run(`var keys=[], beacon=navigator.sendBeacon, clock0=1e12;
      Date.now=()=>clock0+performance.now();
      navigator.sendBeacon=(url,body)=>{ const b=JSON.parse(body); if(url==='/api/start-timing'&&b.kind==='key') keys.push(b); return beacon(url,body) }`);
    p.at=()=>p.run('Date.now()');
    p.keys=()=>JSON.parse(p.run('JSON.stringify(keys)'));
    p.cur=()=>p.run('cur.videoId');
    return p;
  };

  const p=await harness();
  const press=p.at()-600;   // the hold began 600 ms before keys.py calls it a hold
  p.run(`command({cmd:'skimstart',at:${press},got:${press+610}})`);
  assert.equal(p.cur(),'b','A hold skips at once: it is the press\'s own skip');
  assert.ok(p.run('!!skim'),'...and skims on');
  p.tick(1000);
  assert.equal(p.events().filter(e=>e.kind==='early').length,1,'Each step is a skip the worker hears');
  p.tick(499);
  assert.equal(p.cur(),'b','A track sounds 1.5 s before the next step, long enough for a glance');
  p.tick(101);
  assert.equal(p.cur(),'c');
  p.tick(1600);
  assert.equal(p.cur(),'d');
  p.run(`command({cmd:'skimstop',at:${p.at()-300},got:${p.at()-10}})`);
  assert.equal(p.cur(),'c','A release pressed before the latest step stays on the track the listener let go on');
  assert.ok(!p.run('skim'),'The release ends the skim');
  assert.equal(p.run("$('status').textContent"),'Остаёмся на этом треке');
  p.tick(5000);
  assert.equal(p.cur(),'c','Nothing skips after the release');
  assert.deepEqual(p.keys().map(k=>[k.cmd,k.did]),[['skimstart','skim'],['skimstop','stop']],
    'The hold leaves two key lines, its steps none');
  await settle();
  assert.equal(p.events().filter(e=>e.kind==='early').length,2,'The step taken back sends no skip');

  const inTime=await harness();
  const at=inTime.at();
  inTime.run(`command({cmd:'skimstart',at:${at-600},got:${at}})`); inTime.tick(1700);
  assert.equal(inTime.cur(),'c');
  inTime.run(`command({cmd:'skimstop',at:${inTime.at()-50},got:${inTime.at()}})`);
  inTime.tick(3000);
  assert.equal(inTime.cur(),'c','A release after the latest step stays where it is');

  const hidden=await harness();
  hidden.run("document.visibilityState='hidden'");
  hidden.run(`command({cmd:'skimstart',at:${hidden.at()},got:${hidden.at()}})`);
  assert.ok(hidden.run('emergencyPaused'),'With the window hidden a hold pauses, as it always did');
  assert.equal(hidden.cur(),'a');
  hidden.run(`command({cmd:'skimstop',at:${hidden.at()+400},got:${hidden.at()+400}})`);
  assert.ok(hidden.run('emergencyPaused'),'...and its release changes nothing');
  hidden.run(`command({cmd:'skimstart',at:${hidden.at()+5000},got:${hidden.at()+5000}})`);
  assert.ok(!hidden.run('emergencyPaused'),'The next hold resumes');

  const overtaken=await harness();   // a busy worker: the release came before the start
  const held=overtaken.at()-2000;
  overtaken.run(`command({cmd:'skimstop',at:${held+900},got:${held+900}})`);
  overtaken.run(`command({cmd:'skimstart',at:${held},got:${held+4500}})`);
  assert.equal(overtaken.cur(),'b','A hold already over skips once');
  overtaken.tick(5000);
  assert.equal(overtaken.cur(),'b','...and never skims');

  const tapped=await harness();   // a tap after the hold overtook the hold's release
  const t0=tapped.at();
  tapped.run(`command({cmd:'skimstart',at:${t0-600},got:${t0}})`); tapped.tick(1700);
  assert.equal(tapped.cur(),'c');
  tapped.run(`command({cmd:'altx',at:${tapped.at()-20},got:${tapped.at()}})`);
  assert.equal(tapped.cur(),'d','The tap skips');
  assert.ok(!tapped.run('skim'),'...and ends the skim');
  tapped.run(`command({cmd:'skimstop',at:${tapped.at()-100},got:${tapped.at()}})`);
  tapped.tick(5000);
  assert.equal(tapped.cur(),'d','The late release changes nothing');

  const forgotten=await harness();
  forgotten.run(`command({cmd:'skimstart',at:${forgotten.at()},got:${forgotten.at()}})`);
  forgotten.run("q=[]; refill=()=>{}");   // nothing more to skim to: the skim waits
  forgotten.tick(31000);
  assert.ok(!forgotten.run('skim'),'A skim whose release never came ends by itself');

  // A step whose track is slow to sound (#100: the track left plays on meanwhile) waits, and a release in that time
  // stays on the track the listener still hears.
  const slow=await harness();
  slow.run(`command({cmd:'skimstart',at:${slow.at()-600},got:${slow.at()}})`);
  assert.equal(slow.cur(),'b');
  slow.run("Audio.prototype.play=function(){ this.paused=false; return Promise.resolve() }");   // no 'playing' yet
  slow.tick(1600);
  assert.equal(slow.run('handoff?.track.videoId'),'b','The step to c waits for c to sound, b still heard');
  slow.tick(4000);
  assert.equal(slow.run('handoff?.track.videoId'),'b','No further step while the track on show has not sounded');
  slow.run(`command({cmd:'skimstop',at:${slow.at()-30},got:${slow.at()}})`);
  assert.equal(slow.cur(),'b','A release while the track left is heard stays on it');
  assert.ok(!slow.run('handoff'));
  slow.tick(3000); await settle();
  assert.deepEqual(slow.events().filter(e=>e.kind==='early').map(e=>e.videoId),['a'],'...and the step to c sends no skip');

  // A hold that begins while a skip waits for its track: that skip is the press's own, and the skim steps on only
  // once the track has sounded the dwell.
  const during=await harness();
  during.run("var realPlay=Audio.prototype.play; Audio.prototype.play=function(){ this.paused=false; return Promise.resolve() }");
  during.run(`command({cmd:'altx',at:${during.at()},got:${during.at()}})`);
  during.tick(300);
  during.run(`command({cmd:'skimstart',at:${during.at()-600},got:${during.at()}})`);
  assert.ok(during.run('!!skim'));
  assert.equal(during.run('laterSkips.length'),0,'No press is kept to skip the awaited track the moment it sounds');
  during.tick(2000);
  during.run('Audio.prototype.play=realPlay; X.audio.listeners.playing()');   // b sounds now
  assert.ok(!during.run('handoff'));
  assert.equal(during.cur(),'b');
  during.tick(1400);
  assert.equal(during.cur(),'b','b sounds its dwell first');
  during.tick(200);
  assert.equal(during.cur(),'c');
  assert.equal(during.run('LIVE.handover()'),null,'A page swap waits for the skim to end');
  during.run(`command({cmd:'skimstop',at:${during.at()},got:${during.at()}})`);
  assert.ok(!during.run('skim'),'The release ends the skim, and with it the wait of a page swap');

  // A hold whose release was lost: the next hold ends it and skims anew.
  const lost=await harness();
  lost.run(`command({cmd:'skimstart',at:${lost.at()-600},got:${lost.at()}})`); lost.tick(1700);
  assert.equal(lost.cur(),'c');
  lost.run(`command({cmd:'skimstart',at:${lost.at()-600},got:${lost.at()}})`);
  assert.equal(lost.cur(),'c','The new hold\'s press came before the last step: it is taken back to b, and the new hold skips b');
  lost.tick(1000); await settle();
  assert.deepEqual(lost.events().filter(e=>e.kind==='early').map(e=>e.videoId),['a','b'],'a and b each left once');
  assert.deepEqual(lost.keys().map(k=>k.did),['skim','skim']);

  // A short hold whose skimstart reached the page after the release (a busy worker): the press's own skip stays.
  const lateStart=await harness();
  const l0=lateStart.at();
  lateStart.run(`command({cmd:'skimstart',at:${l0-900},got:${l0}})`);
  lateStart.run(`command({cmd:'skimstop',at:${l0-50},got:${l0+5}})`);
  lateStart.tick(3000); await settle();
  assert.equal(lateStart.cur(),'b','A hold whose release came before its first step still skips once');
  assert.equal(lateStart.events().filter(e=>e.kind==='early').length,1);

  // A hold while a track on show still loads, nothing sounding: its own skip passes it at once, as a tap would, and
  // the skim then waits for the next track to sound.
  const waiting=await harness();
  waiting.run("var realPlay=Audio.prototype.play; Audio.prototype.play=function(){ this.paused=false; return Promise.resolve() }");
  waiting.run(`command({cmd:'altx',at:${waiting.at()},got:${waiting.at()}})`); waiting.tick(300);
  waiting.run('leftStopped()');
  assert.ok(!waiting.run('handoff')&&!waiting.run('started'),'b is on show, silent, still loading');
  waiting.run(`command({cmd:'skimstart',at:${waiting.at()-600},got:${waiting.at()}})`);
  assert.equal(waiting.cur(),'c','The hold skips the loading track at once');
  waiting.tick(4000);
  assert.equal(waiting.cur(),'c','No later step past a track that has not sounded');
  waiting.run('Audio.prototype.play=realPlay');

  // A tap pressed after the release, then the hold's late start: two skips, never a skip and an undo.
  const order=await harness();
  const o0=order.at();
  order.run(`command({cmd:'skimstop',at:${o0-300},got:${o0}})`);
  order.run(`command({cmd:'altx',at:${o0-100},got:${o0}})`);
  order.run(`command({cmd:'skimstart',at:${o0-1000},got:${o0+20}})`);
  assert.equal(order.cur(),'c','The tap and the hold each skip once');
  // The hold's release came first, then its late start, then a tap pressed after the release: two skips.
  const order2=await harness();
  const r0=order2.at();
  order2.run(`command({cmd:'skimstop',at:${r0-300},got:${r0}})`);
  order2.run(`command({cmd:'skimstart',at:${r0-1000},got:${r0+5}})`);
  order2.tick(50);
  order2.run(`command({cmd:'altx',at:${order2.at()},got:${order2.at()}})`);
  assert.equal(order2.cur(),'c','A tap right after a late hold is a skip of its own, never an undo');

  // A step that throws still leaves the skim its end, and with it page swaps (#544).
  const thrown=await harness();
  thrown.run(`command({cmd:'skimstart',at:${thrown.at()-600},got:${thrown.at()}})`);
  thrown.run("var realAltx=altx; altx=()=>{ throw new Error('step failed') }");
  try{ thrown.tick(1700) }catch(e){ assert.equal(e.message,'step failed') }
  thrown.run('altx=realAltx');
  thrown.tick(31000);
  assert.ok(!thrown.run('skim'),'A skim whose step threw ends by itself');

  // Another window starts playing: a skim here ends and this window gives way.
  const yielded=await harness();
  yielded.run(`command({cmd:'skimstart',at:${yielded.at()-600},got:${yielded.at()}})`);
  yielded.tick(300);
  yielded.run("api=async url=>url==='/api/alive'?{active:'another-page'}:[]");
  const gave=await yielded.run('yieldIfAnotherPlays()');
  assert.equal(gave,true,'This window gives way');
  assert.ok(!yielded.run('skim'),'...and its skim ends');
  yielded.tick(5000);
  assert.ok(yielded.run('X.audio.paused'),'Nothing steps on in the window that gave way');

  const paused=await harness();
  paused.run('emergencyPause()');
  paused.run(`command({cmd:'skimstart',at:${paused.at()},got:${paused.at()}})`);
  assert.ok(!paused.run('emergencyPaused'),'A hold on a paused player resumes it, the window shown or not');

  // The exe's key window hands the hold to the page first (#541); the worker's copy is a twin.
  const listeners=[];
  const win=await harness({chrome:{webview:{addEventListener(kind,fn){ if(kind==='message') listeners.push(fn) }}}});
  const send=data=>listeners.forEach(fn=>fn({data}));
  const w0=win.at();
  send({cmd:'skimstart',at:w0-600,via:'window'});
  assert.equal(win.cur(),'b');
  win.run(`command({cmd:'skimstart',at:${w0-600},got:${w0+900}})`);
  win.tick(1700);
  assert.equal(win.cur(),'c','The worker\'s copy of the hold starts no second skim');
  send({cmd:'skimstop',at:win.at()-20,via:'window'});
  win.run(`command({cmd:'skimstop',at:${win.at()-20},got:${win.at()+800}})`);
  win.tick(3000);
  assert.equal(win.cur(),'c');
  assert.deepEqual(win.keys().map(k=>[k.cmd,k.did,k.via]),
    [['skimstart','skim','window'],['skimstart','twin','worker'],['skimstop','stop','window'],['skimstop','twin','worker']]);

  // Every poll says whether this window can skim.
  const asks=await harness();
  asks.run("var asked=[], answer; api=url=>{ asked.push(url); return new Promise(r=>{ answer=r }) }; poll()");
  await settle();
  asks.run("document.visibilityState='hidden'; answer({})"); await settle();
  const urls=JSON.parse(asks.run('JSON.stringify(asked)'));
  assert.ok(urls[0].includes('&skim=shown')&&urls[1].includes('&skim=hidden'),urls.join(' '));
}
// #575: keys.py sends altx as the skip key goes down, so a press that goes on to a hold has already skipped: its
// skimstart (same press time) skims on from that skip with no second step; a hidden window takes that skip back and
// pauses; altxundo (right Ctrl was part of a shortcut) takes the skip back while it is open, also when it comes first.
async function testSkipOnKeyDown(){
  const harness=async(globals={})=>{
    const p=gestureHarness('',null,globals);
    await p.start();
    p.run(`var keys=[], beacon=navigator.sendBeacon, clock0=1e12;
      Date.now=()=>clock0+performance.now();
      navigator.sendBeacon=(url,body)=>{ const b=JSON.parse(body); if(url==='/api/start-timing'&&b.kind==='key') keys.push(b); return beacon(url,body) }`);
    p.at=()=>p.run('Date.now()');
    p.keys=()=>JSON.parse(p.run('JSON.stringify(keys)')).map(k=>[k.cmd,k.did]);
    p.cur=()=>p.run('cur.videoId');
    return p;
  };

  const held=await harness();
  const h0=held.at();
  held.run(`command({cmd:'altx',at:${h0},got:${h0+5}})`);
  assert.equal(held.cur(),'b','The press skips as the key goes down');
  held.tick(600);
  held.run(`command({cmd:'skimstart',at:${h0},got:${held.at()}})`);
  assert.equal(held.cur(),'b','The hold goes on from the press\'s skip: no second step');
  assert.ok(held.run('!!skim'),'...and skims');
  held.tick(800);
  assert.equal(held.cur(),'b','The track the press skipped to still sounds its 1.5 s, counted from that skip');
  held.tick(200);
  assert.equal(held.cur(),'c','The next step comes 1.5 s after the press\'s skip sounded');
  held.run(`command({cmd:'skimstop',at:${held.at()-400},got:${held.at()}})`);
  assert.equal(held.cur(),'b','A release before the latest step goes back to the track let go on');
  held.tick(3000);
  assert.equal(held.cur(),'b','The press\'s own skip is never taken back by the release');
  assert.deepEqual(held.keys(),[['altx','skip'],['skimstart','skim'],['skimstop','stop']]);

  const hidden=await harness();
  hidden.run("document.visibilityState='hidden'");
  const d0=hidden.at();
  hidden.run(`command({cmd:'altx',at:${d0},got:${d0+5}})`);
  assert.equal(hidden.cur(),'b','A hidden window skips at once too');
  hidden.tick(600);
  hidden.run(`command({cmd:'skimstart',at:${d0},got:${hidden.at()}})`);
  assert.equal(hidden.cur(),'a','A hold with the window hidden takes the press\'s skip back...');
  assert.ok(hidden.run('emergencyPaused'),'...and pauses the track the listener chose');
  assert.deepEqual(hidden.keys(),[['altx','skip'],['skimstart','pause']]);
  await settle();
  assert.equal(hidden.events().filter(e=>e.kind==='early').length,0,'The skip taken back teaches the picks nothing');

  const shortcut=await harness();
  const s0=shortcut.at();
  shortcut.run(`command({cmd:'altx',at:${s0},got:${s0+5}})`);
  shortcut.tick(100);
  shortcut.run(`command({cmd:'altxundo',at:${s0},got:${shortcut.at()}})`);
  assert.equal(shortcut.cur(),'a','Right Ctrl in a shortcut: its skip is taken back');
  assert.equal(shortcut.run("$('status').textContent"),'Пропуск отменён');
  shortcut.tick(3000);
  assert.equal(shortcut.cur(),'a');
  assert.deepEqual(shortcut.keys(),[['altx','skip'],['altxundo','undo']]);

  const first=await harness();   // the undo overtook its press (each goes out on its own thread)
  const f0=first.at();
  first.run(`command({cmd:'altxundo',at:${f0},got:${f0+5}})`);
  first.run(`command({cmd:'altx',at:${f0},got:${f0+9}})`);
  assert.equal(first.cur(),'a','A press whose undo came first does not skip');
  first.run(`command({cmd:'altx',at:${f0+2000},got:${f0+2005}})`);
  assert.equal(first.cur(),'b','The next press skips as usual');
  assert.deepEqual(first.keys(),[['altxundo','undo'],['altx','undone'],['altx','skip']]);

  const late=await harness();
  const l0=late.at();
  late.run(`command({cmd:'altx',at:${l0},got:${l0+5}})`);
  late.tick(300);
  late.run(`command({cmd:'altxundo',at:${l0},got:${late.at()}})`);
  assert.equal(late.cur(),'b','An undo after the skip was kept changes nothing');
  assert.deepEqual(late.keys(),[['altx','skip'],['altxundo','empty']]);

  const overtook=await harness();   // a busy worker handed the hold to the page before its press
  const o0=overtook.at()-600;
  overtook.run(`command({cmd:'skimstart',at:${o0},got:${overtook.at()}})`);
  assert.equal(overtook.cur(),'b');
  overtook.run(`command({cmd:'altx',at:${o0},got:${overtook.at()+20}})`);
  assert.equal(overtook.cur(),'b','The press that came after its own hold does not skip again');
  assert.deepEqual(overtook.keys(),[['skimstart','skim'],['altx','twin']]);

  const ended=await harness();   // ...and its release too: the hold is over before the press comes
  const e0=ended.at()-900;
  ended.run(`command({cmd:'skimstart',at:${e0},got:${ended.at()}})`);
  ended.tick(50);
  ended.run(`command({cmd:'skimstop',at:${e0+700},got:${ended.at()}})`);
  assert.equal(ended.cur(),'b');
  ended.run(`command({cmd:'altx',at:${e0},got:${ended.at()+20}})`);
  assert.equal(ended.cur(),'b','A press that came after its whole hold does not skip again');
  assert.deepEqual(ended.keys(),[['skimstart','skim'],['skimstop','stop'],['altx','undone']]);

  const hiddenLate=await harness();   // a hidden window: the hold paused before its press came
  hiddenLate.run("document.visibilityState='hidden'");
  const n0=hiddenLate.at()-600;
  hiddenLate.run(`command({cmd:'skimstart',at:${n0},got:${hiddenLate.at()}})`);
  assert.ok(hiddenLate.run('emergencyPaused'),'The hold pauses');
  hiddenLate.run(`command({cmd:'altx',at:${n0},got:${hiddenLate.at()+20}})`);
  assert.equal(hiddenLate.cur(),'a','The press that came after its hold neither skips...');
  assert.ok(hiddenLate.run('emergencyPaused'),'...nor plays again');
  assert.deepEqual(hiddenLate.keys(),[['skimstart','pause'],['altx','undone']]);

  // A press while a skip still waits for its track is kept (#479); when the press becomes a hold, the skip that waits
  // is the hold's, as before, and the kept press goes: the skim steps on only after the awaited track's dwell.
  const waiting=await harness();
  waiting.run("var realPlay=Audio.prototype.play; Audio.prototype.play=function(){ this.paused=false; return Promise.resolve() }");
  waiting.run(`command({cmd:'altx',at:${waiting.at()-1000},got:${waiting.at()}})`);
  waiting.tick(300);
  const k0=waiting.at();
  waiting.run(`command({cmd:'altx',at:${k0},got:${k0+5}})`);
  assert.equal(waiting.run('laterSkips.length'),1,'The press is kept for the track that has not sounded');
  waiting.tick(600);
  waiting.run(`command({cmd:'skimstart',at:${k0},got:${waiting.at()}})`);
  assert.equal(waiting.run('laterSkips.length'),0,'The hold takes the waiting skip as its own, and the kept press goes');
  waiting.run('Audio.prototype.play=realPlay; X.audio.listeners.playing()');   // b sounds now
  assert.equal(waiting.cur(),'b');
  waiting.tick(1400);
  assert.equal(waiting.cur(),'b','b sounds its dwell first');
  waiting.tick(200);
  assert.equal(waiting.cur(),'c');

  const listeners=[];
  const win=await harness({chrome:{webview:{addEventListener(kind,fn){ if(kind==='message') listeners.push(fn) }}}});
  const send=data=>listeners.forEach(fn=>fn({data}));
  const w0=win.at();
  send({cmd:'altx',at:w0,via:'window'});
  send({cmd:'altxundo',at:w0,via:'window'});
  assert.equal(win.cur(),'a','The exe\'s key window hands the undo over too');
  win.run(`command({cmd:'altx',at:${w0},got:${w0+900}})`);
  win.run(`command({cmd:'altxundo',at:${w0},got:${w0+950}})`);
  assert.equal(win.cur(),'a','The worker\'s copies are twins');
}
async function testSkipThroughTheExeWindow(){
  const harness=async()=>{
    const listeners=[];
    const p=gestureHarness('',null,{chrome:{webview:{addEventListener(kind,fn){ if(kind==='message') listeners.push(fn) }}}});
    await p.start();
    p.run(`var keys=[], beacon=navigator.sendBeacon;
      navigator.sendBeacon=(url,body)=>{ const b=JSON.parse(body); if(url==='/api/start-timing'&&b.kind==='key') keys.push(b); return beacon(url,body) }`);
    p.window=data=>listeners.forEach(fn=>fn({data:JSON.parse(JSON.stringify(data))}));
    p.keys=()=>JSON.parse(p.run('JSON.stringify(keys)'));
    assert.equal(listeners.length,1,'The page listens to the exe');
    return p;
  };

  const p=await harness();
  p.window({cmd:'altx',at:1000,via:'window'});
  assert.equal(p.run('cur.videoId'),'b','A press through the window skips at once, with no worker');
  p.tick(10);
  p.run("command({cmd:'altx',at:1000,got:2657})");   // the worker's copy, 1.6 s after the press
  p.tick(400);
  assert.equal(p.run('cur.videoId'),'b','The worker\'s copy of the same press neither undoes nor skips again');
  assert.deepEqual(p.keys().map(k=>[k.did,k.via]),[['skip','window'],['twin','worker']]);
  assert.equal(p.keys()[1].got,2657,'The twin\'s record keeps how long the worker held the press');

  const quick=await harness();
  quick.window({cmd:'altx',at:1000,via:'window'}); quick.tick(100);
  quick.window({cmd:'altx',at:1120,via:'window'});
  assert.equal(quick.run('cur.videoId'),'a','Two presses 120 ms apart through the window restore the track left');
  quick.run("command({cmd:'altx',at:1000,got:3000})"); quick.run("command({cmd:'altx',at:1120,got:3010})");
  quick.tick(400);
  assert.equal(quick.run('cur.videoId'),'a','Their late worker copies change nothing');
  assert.deepEqual(quick.keys().map(k=>k.did),['skip','restore','twin','twin']);

  const first=await harness();   // the worker was quick this time: its copy came first, and the window's is the twin
  first.run("command({cmd:'altx',at:1000,got:1005})"); first.tick(300);
  first.window({cmd:'altx',at:1000,via:'window'}); first.tick(300);
  assert.equal(first.run('cur.videoId'),'b');
  assert.deepEqual(first.keys().map(k=>[k.did,k.via]),[['skip','worker'],['twin','window']]);

  const paused=await harness();
  paused.run('emergencyPause()');
  paused.window({cmd:'altx',at:5,via:'window'});
  assert.deepEqual(paused.keys(),[],'A window whose music is paused leaves the press to the worker');
  paused.run("command({cmd:'altx',at:5,got:6})");
  assert.deepEqual(paused.keys().map(k=>k.did),['paused'],'...which gives it to the page as before');

  // The two taps of one gesture go the same way, whichever way the first one went.
  const mixed=await harness();   // the first tap comes at a silent moment and is left to the worker
  mixed.run('X.audio.paused=true');
  mixed.window({cmd:'altx',at:1000,via:'window'});
  mixed.run('X.audio.paused=false'); mixed.tick(120);
  mixed.window({cmd:'altx',at:1120,via:'window'});
  assert.deepEqual(mixed.keys(),[],'A second tap within 200 ms of one left to the worker goes to the worker too');
  mixed.run("command({cmd:'altx',at:1000,got:2500})"); mixed.run("command({cmd:'altx',at:1120,got:2510})");
  assert.equal(mixed.run('cur.videoId'),'a','...where the two bunched copies restore, as they always did');
  const opened=await harness();   // the first tap skipped through the window, and the music is silent for a moment
  opened.window({cmd:'altx',at:1000,via:'window'});
  opened.run('X.audio.paused=true'); opened.tick(120);
  opened.window({cmd:'altx',at:1120,via:'window'});
  assert.equal(opened.run('cur.videoId'),'a','The second tap of a gesture opened through the window restores');

  const giving=await harness();   // another page is taking the keys over: the worker decides who gets the press
  giving.run('yielding=1');
  giving.window({cmd:'altx',at:2000,via:'window'});
  assert.deepEqual(giving.keys(),[],'While this window gives way, a press goes to the worker');

  const other=await harness();
  other.window({cmd:'volup',at:5,via:'window'}); other.window({cmd:'altx',at:6});
  assert.deepEqual(other.keys(),[],'Only a skip that the exe\'s window handed over is taken this way');
  assert.equal(other.run('cur.videoId'),'a');
}
// Issue #569: every change of track sends one record of how the window drew it, so the owner's own window can be read
// in worker.log (player: frames): frames over 2 s, the late ones, the worst gap, the first frame after the change and
// the time from the key press to it. A hidden window, which draws no frames, still sends its record.
async function testChangeOfTrackSendsItsFrames(){
  const frames=[], seen=[];
  const p=gestureHarness('',null,{requestAnimationFrame:fn=>frames.push(fn),
    navigator:{sendBeacon(url,body){ const b=JSON.parse(body); if(b.kind==='frames') seen.push(b); return true }}});
  const draw=(ms,count)=>{ for(let i=0;i<count;i++){ p.tick(ms); const due=frames.splice(0); due.forEach(fn=>fn()) } };
  await p.start();
  draw(16,200); seen.length=0;   // the first track's own watch is over
  p.run('command({cmd:\'altx\',at:Date.now()-150,got:Date.now()})');
  draw(80,1);    // the change's own frame is slow
  draw(16,60); draw(40,3); draw(16,80);
  assert.equal(seen.length,1,'One record per change, once its 2 s are over');
  const r=seen[0];
  assert.equal(r.cause,'skip'); assert.equal(r.v,'b'); assert.equal(r.first_ms,80);
  assert.ok(r.press_ms>=150&&r.press_ms<400,`from the press to the first frame: ${r.press_ms}`);
  assert.equal(r.late,3,'Frames more than 25 ms after the one before are late'); assert.equal(r.worst_ms,40);
  assert.equal(r.busy_ms,null,'No Long Animation Frames in this browser: nothing is said about them');
  assert.equal(r.shown,true);

  seen.length=0;
  p.run('showTrack()'); draw(16,140);   // the same track shown again, as a page swapped in place does
  assert.equal(seen.length,0,'No record when the track on show did not change');

  // A skip whose next track sounds (and comes on show) 400 ms after the press, past the 200 ms gesture: the press
  // time is kept for the record.
  p.run("var realPlay=Audio.prototype.play; Audio.prototype.play=function(){ this.paused=false; return Promise.resolve() }");   // no 'playing' yet
  p.run('command({cmd:\'altx\',at:Date.now()-450,got:Date.now()})');   // the harness's Date does not move with tick()
  p.tick(400);
  p.run('X.audio.paused=false; X.audio.listeners.playing()');
  draw(16,140);
  assert.equal(seen.length,1); assert.equal(seen[0].cause,'skip'); assert.equal(seen[0].v,'c');
  assert.ok(seen[0].press_ms>=450&&seen[0].press_ms<700,`the press time outlives the gesture: ${seen[0].press_ms}`);
  p.run('Audio.prototype.play=realPlay');

  // A skip taken back by a quick second tap: the track coming back is a change of its own, 'restore'.
  seen.length=0;
  p.run('command({cmd:\'altx\',at:Date.now(),got:Date.now()})'); p.tick(100);
  p.run('command({cmd:\'altx\',at:Date.now()+100,got:Date.now()})');
  draw(16,140);
  assert.deepEqual(seen.map(r=>[r.cause,r.v]),[['skip','d'],['restore','c']]);

  seen.length=0;
  await p.run("nextTrack('end')"); await settle();
  p.tick(3500);   // no frame at all: a hidden window
  assert.equal(seen.length,1,'A window that draws nothing still sends its record');
  assert.equal(seen[0].cause,'end'); assert.equal(seen[0].frames,0); assert.equal(seen[0].first_ms,null);
  assert.equal(seen[0].span_ms,3000,'It says how long it watched for nothing');
}
async function testChangeFramesNameLongFramesAndLoads(){
  // #587: each long frame of the 2 s after a change, when it came and what took it, and the frames and pictures the
  // page started loading meanwhile.
  const frames=[], seen=[], observers=[];
  class Observer{
    constructor(fn){ this.fn=fn; this.held=[]; observers.push(this) }
    observe(options){ this.type=options.type }
    takeRecords(){ return this.held.splice(0) }
    disconnect(){ this.off=true }
  }
  Observer.supportedEntryTypes=['long-animation-frame','resource'];
  const made=[];
  class Mutations{
    constructor(fn){ this.fn=fn; this.held=[]; made.push(this) }
    observe(){}
    takeRecords(){ return this.held.splice(0) }
    disconnect(){ this.off=true }
  }
  const p=gestureHarness('',null,{requestAnimationFrame:fn=>frames.push(fn),PerformanceObserver:Observer,MutationObserver:Mutations,
    navigator:{sendBeacon(url,body){ const b=JSON.parse(body); if(b.kind==='frames') seen.push(b); return true }}});
  const draw=(ms,count)=>{ for(let i=0;i<count;i++){ p.tick(ms); const due=frames.splice(0); due.forEach(fn=>fn()) } };
  await p.start();
  draw(16,200); seen.length=0;
  p.run('command({cmd:\'altx\',at:Date.now(),got:Date.now()})');
  const t0=p.run('performance.now()');
  const watching=type=>observers.filter(o=>o.type===type&&!o.off).at(-1);
  draw(16,20);   // 320 ms after the change: a video frame and a picture go into the page
  const element=(tagName,src,inner=[])=>({nodeType:1,tagName,src,querySelectorAll:()=>inner});
  made.at(-1).fn([{addedNodes:[{nodeType:3},element('DIV','',[element('IFRAME','http://localhost/video?v=x')])]}]);
  draw(16,5);    // 400 ms: a picture whose load has not ended when the watch does
  made.at(-1).fn([{addedNodes:[element('IMG','https://i.ytimg.com/vi/x/hq1.jpg')]}]);
  watching('long-animation-frame').held.push(
    {startTime:t0-400,duration:60,renderStart:t0-350,scripts:[],blockingDuration:10},           // before the change
    {startTime:t0+310,duration:140.4,renderStart:t0+448,scripts:[],blockingDuration:88},        // no script, no rendering
    {startTime:t0-20,duration:70,renderStart:t0-10,scripts:[],blockingDuration:20},             // began before, ended inside
    {startTime:t0+700,duration:30,renderStart:t0+720,scripts:[],blockingDuration:0},            // under 50 ms
    {startTime:t0+900,duration:70,renderStart:t0+910,scripts:[{startTime:t0+900,duration:8}],blockingDuration:20});
  watching('resource').held.push(
    {startTime:t0+330,duration:300,responseEnd:t0+900,initiatorType:'iframe',name:'http://localhost/video?v=x'},
    {startTime:t0+40,duration:51,initiatorType:'img',name:'https://i.ytimg.com/vi/y/hq2.jpg'},   // loaded outside the page
    {startTime:t0+50,duration:9,initiatorType:'fetch'},{startTime:t0-50,duration:9,initiatorType:'img'});
  draw(16,120);
  assert.equal(seen.length,1);
  assert.equal(seen[0].long,'310+140r2s0b88,-20+70r60s0b20,900+70r60s1b20','Long frames of the watch: when, how long, rendering, scripts, blocking');
  assert.equal(seen[0].loads,'i40+51,f320+580,i400',
    'When each frame or picture went into the page, or began loading outside it, and until its load ended inside the watch');
  assert.ok(observers.every(o=>o.off)&&made.every(o=>o.off),'The observers stop with the watch');

  seen.length=0;
  p.run('command({cmd:\'altx\',at:Date.now()+1000,got:Date.now()})');
  draw(16,140);
  assert.deepEqual([seen[0].long,seen[0].loads],['',''],'Looked and found none');
}
async function testStallAfterStartIsRecorded(){
  const p=gestureHarness();
  p.run(`var stalls=[], beacon=navigator.sendBeacon;
    navigator.sendBeacon=(url,body)=>{ const b=JSON.parse(body); if(url==='/api/start-timing'&&b.kind==='stall') stalls.push(b); return beacon(url,body) }`);
  const stalls=()=>JSON.parse(p.run('JSON.stringify(stalls)'));
  await p.run('play()'); await settle();
  assert.equal(p.run('cur.videoId'),'a');   // the harness's file sounds inside play()

  p.tick(2000);
  p.run('X.audio.currentTime=7.25; X.audio.held=true; X.audio.listeners.waiting()');
  p.tick(3000);
  p.run('X.audio.listeners.playing()');
  assert.equal(stalls().length,1,'One record when the track sounds again');
  const {pid,...record}=stalls()[0];
  assert.equal(pid,p.run('PID'));
  assert.deepEqual(record,{kind:'stall',v:'a',ended:'playing',stall_ms:3000,at_ms:7250,after_ms:2000,held:true});

  p.run('X.audio.listeners.waiting()'); p.tick(150); p.run('X.audio.listeners.playing()');
  p.run('X.audio.seeking=true; X.audio.listeners.waiting()'); p.tick(4000);
  p.run('X.audio.seeking=false; X.audio.listeners.playing()');
  assert.equal(stalls().length,1,'A wait under 200 ms and the wait of a seek are not stalls');

  p.run('X.audio.listeners.waiting()'); p.tick(1500);
  p.run('X.audio.paused=true; X.audio.listeners.pause()');
  assert.equal(stalls().length,2,'A stall the listener leaves is recorded when it is left');
  assert.deepEqual([stalls()[1].ended,stalls()[1].stall_ms],['left',1500]);
  p.run('X.audio.listeners.playing()');
  assert.equal(stalls().length,2,'Each stall is recorded once');

  // A track skipped while it stood sounds on until the next one does (#100): when it plays on, the listener had left it.
  p.run("q=[tracks[1]]; primeQueue(); X.audio.paused=false; X.audio.listeners.waiting()");
  p.tick(1000);
  p.run("B.local.files.get('b').play=function(){ this.paused=false; return Promise.resolve() }");
  await p.run("nextTrack('skip')"); await settle();
  assert.equal(p.run("handoff?.audio===B.local.files.get('a')"),true,'The skipped track is left sounding');
  p.run("B.local.files.get('a').listeners.playing()");
  assert.deepEqual([stalls().at(-1).ended,stalls().at(-1).v],['left','a']);
}

async function testSilenceBeforeEveryStart(){
  function page(prev=null){
    const p=gestureHarness('',prev);
    p.run(`
      var timings=[], held={}, answer=()=>[];
      var more=['e','f','g'].map(id=>({queue_id:'q-'+id,videoId:id,title:'Song '+id,artists:'Artist',audio_url:'/audio/'+id}));
      var beacon=navigator.sendBeacon;
      navigator.sendBeacon=(url,body)=>{ if(url==='/api/start-timing'&&JSON.parse(body).kind!=='frames') timings.push(JSON.parse(body)); return beacon(url,body) };
      // hold(kind) keeps that kind of request waiting until release(kind); /api/cmd waits for a command, as the worker's does.
      api=(url,body)=>{
        calls.push({url,body});
        if(url.startsWith('/api/cmd')) return new Promise(()=>{});
        const kind=url.startsWith('/api/next')?'next':url==='/api/event'?'event':null;
        if(kind&&held[kind]) return new Promise(resolve=>held[kind].push(resolve));
        return Promise.resolve(kind==='next'?answer():[]);
      };
      var hold=kind=>{ held[kind]=[] };
      var release=kind=>{ const waiting=held[kind]||[]; delete held[kind]; waiting.forEach(resolve=>resolve(kind==='next'?answer():[])) };
      var silentFile=id=>{ B.local.files.get(id).play=function(){ this.paused=false; return Promise.resolve() } };
    `);
    p.timings=()=>JSON.parse(p.run('JSON.stringify(timings)'));
    p.last=()=>p.timings().at(-1);
    p.viaApi=()=>p.run("calls.some(c=>c.url==='/api/start-timing')");
    // The refill that the last start began has its answer: a skip after this waits on a request of its own.
    p.idle=async()=>{ for(let i=0;i<4;i++){ await p.run('refillPending'); await settle() } };
    return p;
  }
  const pick=(record,keys)=>Object.fromEntries(keys.map(k=>[k,record?.[k]]));

  // The first start: the page loads for 300 ms, then the worker takes 2.5 s to name the first track.
  const p=page();
  p.run('q=[]; hold("next")');
  p.tick(300);
  p.run('play()'); await settle();
  p.tick(2500);
  p.run('answer=()=>[tracks[0]]; release("next")'); await settle();
  assert.equal(p.timings().length,1,'The first start sends one record');
  assert.deepEqual(pick(p.last(),['cause','ended','v','silence_ms','page_ms','named_ms','worker_ms','event_ms','next_ms',
    'next_calls','load_ms','audio_ms','preloaded','ready','primed_ms','storage','seek','tries','empty','failed','skips']),
    {cause:'first',ended:'playing',v:'a',silence_ms:2800,page_ms:2800,named_ms:2800,worker_ms:2500,event_ms:0,next_ms:2500,
     next_calls:1,load_ms:2800,audio_ms:0,preloaded:false,ready:0,primed_ms:0,storage:'local',seek:false,tries:1,empty:0,
     failed:0,skips:0},'The first silence counts from the page opening; the element primed by that answer was not preloaded');
  assert.equal(p.last().pid,p.run('PID'));
  assert(Number.isFinite(p.last().left_at),'The record says when the silence began, on the clock the worker shares');

  // A natural end with the next file ready: no silence, and the element was there before the track ended.
  p.run("q=[tracks[1]]; primeQueue(); B.local.files.get('b').readyState=4");
  p.tick(1000);
  p.run('X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  assert.deepEqual(pick(p.last(),['cause','v','silence_ms','preloaded','ready','primed_ms','worker_ms','next_calls']),
    {cause:'end',v:'b',silence_ms:0,preloaded:true,ready:4,primed_ms:1000,worker_ms:0,next_calls:0});

  // A track ends with nothing prepared, while the worker takes 3 s to answer /api/next. (After a skip the track left
  // would play on meanwhile, and the listener would hear no silence: issue #100, testSkipKeepsTheTrackUntilTheNextSounds.)
  await p.idle();
  p.run('q=[]; exploration=null; hold("next"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  p.tick(3000);
  p.run('answer=()=>[tracks[2]]; release("next")'); await settle();
  assert.deepEqual(pick(p.last(),['cause','v','silence_ms','worker_ms','next_ms','next_calls','event_ms']),
    {cause:'end',v:'c',silence_ms:3000,worker_ms:3000,next_ms:3000,next_calls:1,event_ms:0});

  // The end's event POST takes 4 s, and /api/next waits behind it (issue #99).
  await p.idle();
  p.run('q=[]; exploration=null; hold("event"); answer=()=>[tracks[3]]; X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  p.tick(4000);
  p.run('release("event")'); await settle();
  assert.deepEqual(pick(p.last(),['cause','v','silence_ms','event_ms','next_ms','worker_ms']),
    {cause:'end',v:'d',silence_ms:4000,event_ms:4000,next_ms:0,worker_ms:4000});

  // The next file cannot be played: the silence goes on to the track after it.
  p.run(`q=[more[0],more[1]]; primeQueue();
    B.local.files.get('e').play=()=>Promise.reject(Object.assign(new Error('unsupported'),{name:'NotSupportedError'}));
    X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()`); await settle();
  assert.deepEqual(pick(p.last(),['cause','v','failed','fail','tries']),
    {cause:'end',v:'f',failed:1,fail:'Unsupported local file format',tries:2});

  // Right Ctrl skips, and a second tap takes the skip back: two starts, two records.
  p.run('q=[more[2]]; primeQueue(); altx()'); await settle();
  assert.deepEqual(pick(p.last(),['cause','v']),{cause:'alt_x',v:'g'});
  p.run('altx()'); await settle();
  assert.deepEqual(pick(p.last(),['cause','v','preloaded']),{cause:'undo',v:'f',preloaded:true},
    'The restored track sounds again with started already set: its record is sent all the same');

  // A pause during the silence ends the record; Resume asks for the next track and opens a new one, which ends
  // when the window closes while /api/next has still not answered.
  let before=p.timings().length;
  await p.idle();
  p.run('q=[]; exploration=null; hold("next"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  p.tick(1000);
  p.run('emergencyPause()');
  assert.deepEqual(pick(p.last(),['cause','ended','v','silence_ms','worker_ms','pending','next_ms']),
    {cause:'end',ended:'paused',v:undefined,silence_ms:1000,worker_ms:1000,pending:'next',next_ms:1000});
  p.run('resumePlayback()'); await settle();
  p.tick(2000);
  p.fire('pagehide');
  assert.deepEqual(pick(p.last(),['cause','ended','v','silence_ms','worker_ms','pending','next_ms','next_calls']),
    {cause:'resume',ended:'closed',v:undefined,silence_ms:2000,worker_ms:2000,pending:'next',next_ms:2000,next_calls:1});
  assert.equal(p.timings().length,before+2);
  assert.equal(p.viaApi(),false,'The record is a beacon, never an api() call');

  // An /api/next that never answers, then the window closes after 7 s (issue #97): the record still says where.
  const unanswered=page();
  await unanswered.run('play()'); await unanswered.idle();
  unanswered.run('q=[]; exploration=null; hold("next"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  unanswered.tick(7000);
  unanswered.fire('pagehide');
  assert.deepEqual(pick(unanswered.last(),['cause','ended','silence_ms','pending','next_ms','next_calls','worker_ms','named_ms']),
    {cause:'end',ended:'closed',silence_ms:7000,pending:'next',next_ms:7000,next_calls:1,worker_ms:7000,named_ms:undefined});

  // A skip while the named track's audio stays silent (issue #98) counts in the same silence.
  const silent=page();
  await silent.run('play()'); await settle();
  silent.run('silentFile("b"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  silent.tick(2000);
  silent.run('nextTrack("early")'); await settle();
  assert.deepEqual(pick(silent.last(),['cause','v','silence_ms','skips','tries']),
    {cause:'end',v:'c',silence_ms:2000,skips:1,tries:2});
  // A pause while the named track has not sounded, then Resume plays that same track: that start has its record too.
  silent.run('silentFile("d"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  silent.tick(1500);
  silent.run('emergencyPause()');
  assert.deepEqual(pick(silent.last(),['cause','ended','v','silence_ms']),{cause:'end',ended:'paused',v:'d',silence_ms:1500});
  silent.run("delete B.local.files.get('d').play; resumePlayback()"); await settle();
  assert.deepEqual(pick(silent.last(),['cause','ended','v','silence_ms','preloaded']),
    {cause:'resume',ended:'playing',v:'d',silence_ms:0,preloaded:true});
  assert.deepEqual(silent.timings().map(r=>r.cause),['first','end','end','resume']);

  // The page code is replaced in place during a silence: the newer generation sends the record the older one began.
  async function swapped(drop){
    const older=page();
    await older.run('play()'); await older.idle();
    older.run('q=[]; exploration=null; hold("next"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
    const handed=older.run('LIVE.handover()');
    if(drop) delete handed.silence;   // a page from before this change hands no record over
    const newer=page(handed);
    newer.run('q=[]; answer=()=>[tracks[1]]'); await settle();
    // Its first ask went out before the harness answered for the worker; it asks again a second later.
    newer.tick(1500); await settle();
    assert.equal(older.timings().length,1,'The older generation sent only its first start');
    return newer.timings();
  }
  assert.deepEqual((await swapped(false)).map(r=>pick(r,['cause','v','silence_ms'])),[{cause:'end',v:'b',silence_ms:1500}]);
  assert.deepEqual((await swapped(true)).map(r=>pick(r,['cause','v'])),[{cause:'swap',v:'b'}]);

  // "Нет готового трека" twice, then a track.
  const empty=page();
  await empty.run('play()'); await empty.idle();
  empty.run('q=[]; exploration=null; X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();   // the worker names nothing
  empty.tick(1000); await settle();                                              // nothing again
  empty.run('answer=()=>[tracks[1]]');
  empty.tick(1000); await settle();
  assert.deepEqual(pick(empty.last(),['cause','v','empty','next_calls','worker_ms','silence_ms','tries']),
    {cause:'end',v:'b',empty:2,next_calls:3,worker_ms:2000,silence_ms:2000,tries:1});
  for(const each of [unanswered,silent,empty]) assert.equal(each.viaApi(),false);
}
// Right Ctrl skips with nothing prepared after 3 s of listening, while the 3 s timer's /api/next (it carries settled=1,
// so the skip's own request differs from it) has not answered yet. The track starts on that answer, with no second
// /api/next for the track that was left (issue #289).
async function testQuickSkipUsesTheAnswerOnItsWay(){
  async function page(){
    const p=gestureHarness(); await p.start();
    await p.run('refillPending'); await settle();
    p.run(`
      q=[]; exploration=null; var nextAnswers=[];
      api=(url,body)=>{ calls.push({url,body});
        return url.startsWith('/api/next')?new Promise((resolve,reject)=>nextAnswers.push({resolve,reject})):Promise.resolve({}) };
      var answerNext=data=>nextAnswers.shift().resolve(data), failNext=()=>nextAnswers.shift().reject(new Error('HTTP 500'));
    `);
    p.asked=()=>JSON.parse(p.run("JSON.stringify(calls.filter(c=>c.url.startsWith('/api/next')).map(c=>c.url))"));
    p.run("refill().catch(()=>status('Не удалось обновить очередь'))");   // the 3 s timer's request
    assert.deepEqual(p.asked(),['/api/next?view=1&explore=1&settled=1&v=a'],'The timer asks with settled=1 after 3 s heard');
    p.run('altx()'); await settle();
    assert.equal(p.run('cur.videoId'),'a','Nothing is prepared: the skip waits for the worker');
    return p;
  }
  const answer=()=>'answerNext({tracks:[tracks[1]],exploration:[tracks[2],tracks[3]]})';

  // The answer comes after the skip has committed (200 ms).
  const late=await page();
  late.tick(200); await settle();
  late.run(answer()); await settle(); await settle();
  assert.equal(late.run('cur.videoId'),'b','The skip starts the track the answer on its way brought');
  assert.equal(late.run('X.audio.paused'),false,'and it plays before any second /api/next answers');
  assert.equal(late.asked().filter(url=>url.endsWith('v=a')).length,1,'No second /api/next for the track that was left');

  // The answer comes while the skip can still be taken back.
  const early=await page();
  early.tick(100);
  early.run(answer()); await settle(); await settle();
  assert.equal(early.run('cur.videoId'),'b');
  assert.equal(early.run('X.audio.paused'),false);
  assert.deepEqual(early.asked(),['/api/next?view=1&explore=1&settled=1&v=a'],'The open skip sends no request of its own');
  early.tick(100); await settle();
  assert.equal(early.run('altxGesture'),null,'The skip commits as before');

  // An answer on its way that brings nothing: the skip asks for itself, once.
  const nothing=await page();
  nothing.run('answerNext([])'); await settle(); await settle();
  assert.equal(nothing.asked().length,2,'The skip asks again when the answer on its way brought no track');
  assert.equal(nothing.run('cur.videoId'),'a');
  nothing.run(answer()); await settle(); await settle();
  assert.equal(nothing.run('cur.videoId'),'b');
  assert.equal(nothing.run('X.audio.paused'),false);

  // The answer on its way fails: that failure is the timer's, and the skip asks for itself at once.
  const failed=await page();
  failed.run('failNext()'); await settle(); await settle();
  assert.equal(failed.asked().length,2,'The skip asks for itself when the answer on its way failed');
  failed.run(answer()); await settle(); await settle();
  assert.equal(failed.run('cur.videoId'),'b');
  assert.equal(failed.run('X.audio.paused'),false);
}

// The named track's audio never starts: no 'playing', no error, as when its request hangs in the browser (issue #98).
// After 8 s the page plays the first prepared track that is buffered, tells the worker once with the neutral kind
// 'stalled' (not a skip, not unplayable), and puts the stuck track back right after it, once per page.
async function testGiveUpOnAudioThatNeverStarts(){
  function page(){
    const p=gestureHarness();
    p.run(`
      var timings=[], beacon=navigator.sendBeacon;
      navigator.sendBeacon=(url,body)=>{ if(url==='/api/start-timing'&&JSON.parse(body).kind!=='frames') timings.push(JSON.parse(body)); return beacon(url,body) };
      var silentFile=id=>{ B.local.files.get(id).play=function(){ this.paused=false; return Promise.resolve() } };
      var buffered=id=>{ B.local.files.get(id).readyState=4 };
    `);
    p.kinds=()=>p.events().map(e=>e.kind+':'+e.videoId);
    p.queue=()=>JSON.parse(p.run('JSON.stringify(q.map(t=>t.videoId))'));
    p.status=()=>p.dom.get('status').textContent;
    return p;
  }
  // (1) b, the track after a, never starts; c is buffered.
  const p=page(); await p.start();
  p.run('silentFile("b"); buffered("c"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  assert.equal(p.run('cur.videoId'),'b');
  p.tick(7000); await settle();
  assert.equal(p.run('cur.videoId'),'b','The page waits 8 s for the named track');
  assert.equal(p.status(),'Жду звук…');
  p.tick(1000); await settle(); await p.run('eventDelivery');
  assert.equal(p.run('cur.videoId'),'c','After 8 s the buffered track plays');
  assert.equal(p.run('X.audio.paused'),false);
  assert.equal(p.run('started'),true);
  assert.notEqual(p.status(),'Жду звук…');
  assert.deepEqual(p.kinds(),['end:a','stalled:b','start:c'],'One neutral report for the stuck track, no skip and no failure');
  assert.equal(p.events()[1].manual_switch,false);
  assert.deepEqual(p.queue(),['b','d'],'The stuck track is shown next, right after the one that plays');
  assert.equal(p.run("picked.has('q-b')"),false,'and it can still be played');
  assert(p.dom.get('notice').textContent.includes('Song b'));
  assert.deepEqual((({cause,v,failed,fail,tries})=>({cause,v,failed,fail,tries}))(p.run('timings').at(-1)),
    {cause:'end',v:'c',failed:1,fail:'stalled',tries:2},'The silence record counts the give-up as a failure');
  // c ends and b is still silent: a second give-up reports it again, and b is not put back a second time.
  p.run('buffered("d"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  assert.equal(p.run('cur.videoId'),'b','The stuck track comes next');
  p.tick(8000); await settle(); await p.run('eventDelivery');
  assert.equal(p.run('cur.videoId'),'d');
  assert.deepEqual(p.kinds().filter(k=>k.startsWith('stalled')),['stalled:b','stalled:b']);
  assert.deepEqual(p.queue(),[],'A track is put back once per page');
  assert.equal(p.kinds().some(k=>k.startsWith('early')||k.startsWith('unplayable')),false);

  // (2) Nothing else is buffered: the page stays on b and says so, and moves on as soon as a track is buffered.
  const waiting=page(); await waiting.start();
  waiting.run('silentFile("b"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  waiting.tick(10000); await settle();
  assert.equal(waiting.run('cur.videoId'),'b','With nothing buffered the page keeps waiting');
  assert.equal(waiting.status(),'Жду звук…');
  assert.equal(waiting.kinds().some(k=>k.startsWith('stalled')),false);
  waiting.run('buffered("d")');
  waiting.tick(2000); await settle();
  assert.equal(waiting.run('cur.videoId'),'d','It checks again every 2 s, in queue order: c has no data, d has');
  assert.deepEqual(waiting.queue(),['b','c']);

  // (3) No give-up while the listener has paused; after Resume the 8 s count again.
  const paused=page(); await paused.start();
  paused.run('silentFile("b"); buffered("c"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  paused.tick(3000);
  paused.run('emergencyPause()');
  paused.tick(20000); await settle();
  assert.equal(paused.run('cur.videoId'),'b','A pause stops the give-up');
  assert.equal(paused.kinds().some(k=>k.startsWith('stalled')),false);
  paused.run('resumePlayback()'); await settle();
  paused.tick(7000); await settle();
  assert.equal(paused.run('cur.videoId'),'b');
  paused.tick(1000); await settle();
  assert.equal(paused.run('cur.videoId'),'c','After Resume the stuck track is given up 8 s later');

  // (4) The buffered track is an exploration option: the page plays it, and b is still shown next.
  // The worker still offers b, the committed head it was never told had started.
  const option=page(); await option.start();
  option.run(`
    var options=()=>[{...tracks[2],queue_id:-3},{...tracks[3],queue_id:-4}];
    api=async(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/next')?{tracks:[tracks[1]],exploration:options()}:[] };
    silentFile("b"); q=[tracks[1]]; exploration=options();
    primeQueue(); buffered("d"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()`); await settle();
  assert.equal(option.run('cur.videoId'),'b');
  option.tick(8000); await settle(); await option.run('refillPending'); await settle();
  assert.equal(option.run('cur.videoId'),'d');
  assert.equal(option.run('cur.queue_id'),-4);
  assert.equal(option.run('X.audio.paused'),false);
  assert.deepEqual(option.queue(),['b'],'After the next queue answer b is still shown next');
  assert.deepEqual(option.kinds().filter(k=>!k.startsWith('end')),['stalled:b','start:d']);

  // (5) The page code is replaced in place while b is stuck: the newer generation watches b's audio again.
  const older=page(); await older.start();
  older.run('silentFile("b"); buffered("c"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  older.tick(3000);
  const newer=gestureHarness('',older.run('LIVE.handover()'));
  newer.run(`q=[...LIVE.prev.q];   // the harness gave this generation its own fixture queue
    api=(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/cmd')?new Promise(()=>{}):Promise.resolve([]) }`);
  newer.tick(7000); await settle();
  assert.equal(newer.run('cur.videoId'),'b');
  newer.tick(1000); await settle();
  assert.equal(newer.run('cur.videoId'),'c','The newer generation gives b up 8 s after it took over');
  assert.deepEqual(JSON.parse(newer.run('JSON.stringify(q.map(t=>t.videoId))')),['b','d']);

  // (6) The browser refused to start the audio: the page waits for the listener's Play, not for the audio.
  const refused=page(); await refused.start();
  refused.run(`B.local.files.get('b').play=()=>Promise.reject(Object.assign(new Error('autoplay'),{name:'NotAllowedError'}));
    buffered("c"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()`); await settle();
  refused.tick(20000); await settle();
  assert.equal(refused.run('cur.videoId'),'b','A refused start is not a stuck one');
  assert.equal(refused.dom.get('startbtn').hidden,false);
  assert.equal(refused.kinds().some(k=>k.startsWith('stalled')),false);

  // (7) The listener skips the stuck track and takes the skip back at once: the restored track is watched again.
  const undone=page(); await undone.start();
  undone.run('silentFile("b"); buffered("c"); X.audio.currentTime=X.audio.duration; X.audio.listeners.ended()'); await settle();
  undone.tick(3000);
  undone.run('altx()'); await settle();
  assert.equal(undone.run('cur.videoId'),'c','The skip plays the buffered track');
  undone.tick(100);
  undone.run('altx()'); await settle();
  assert.equal(undone.run('cur.videoId'),'b','A second tap within 200 ms brings the stuck track back');
  undone.tick(7900); await settle();
  assert.equal(undone.run('cur.videoId'),'b');
  undone.tick(100); await settle(); await undone.run('eventDelivery');
  assert.equal(undone.run('cur.videoId'),'c','8 s after the undo the restored track is given up, as any stuck track');
  assert.equal(undone.run('X.audio.paused'),false);
  assert.equal(undone.kinds().filter(k=>k.startsWith('stalled')).length,1);

  // A buffered option wins a tie in the choice of the next track; the options offered stay the same.
  const tie=page();
  tie.run(`cur=tracks[0]; q=[]; exploration=[{...tracks[1],queue_id:-2},{...tracks[2],queue_id:-3}]; primeQueue()`);
  assert.equal(tie.run('exploratoryChoice(cur).videoId'),'b','Without data the first option wins a tie');
  tie.run('previewNext=null; buffered("c")');
  assert.equal(tie.run('exploratoryChoice(cur).videoId'),'c','A buffered option wins a tie');
  tie.run(`previewNext=null; exploration[0].session_mood={score:.5}`);
  assert.equal(tie.run('exploratoryChoice(cur).videoId'),'b','A better score still wins over a buffered option');

  // #593: the bet weighs in. While trust was low the choice looked only at the difference, so a far weak option beat
  // a near strong one; the top half by bet was kept two to three times as often.
  const stake=page();
  stake.run(`cur=tracks[0]; q=[]; selection={skip_burst:3};
    exploration=[{...tracks[1],queue_id:-2,bet_score:.9,distances:{a:.12}},{...tracks[2],queue_id:-3,bet_score:.1,distances:{a:.95}}];
    primeQueue()`);
  assert.equal(stake.run('previewNext=null; exploratoryChoice(cur).videoId'),'b','A much stronger option wins over a far weak one');
  stake.run('exploration[0].bet_score=.55; exploration[1].bet_score=.5');
  assert.equal(stake.run('previewNext=null; exploratoryChoice(cur).videoId'),'c','Among close bets the farther option still wins');
  stake.run('exploration[0].bet_score=.55; delete exploration[1].bet_score');
  assert.equal(stake.run('previewNext=null; exploratoryChoice(cur).videoId'),'c','An option without a bet counts as the usual one');
  stake.run(`exploration[0].bet_score=.4; exploration[0].distances={a:.3};
    exploration[1].bet_score=.9; exploration[1].distances={a:.2}`);
  assert.equal(stake.run('previewNext=null; exploratoryChoice(cur).videoId'),'c','A near strong option wins');
  stake.run('exploration[1].vocal_last=true');
  assert.equal(stake.run('previewNext=null; exploratoryChoice(cur).videoId'),'b','A song\'s high bet does not pull it ahead');
  stake.run(`selection={}; exploration[1].vocal_last=false; exploration[0].bet_score=.1; exploration[1].bet_score=.9;
    exploration[0].session_mood={score:.01}`);
  assert.equal(stake.run('previewNext=null; exploratoryChoice(cur).videoId'),'b','With the queue visible the mood alone chooses');
}

// #507 (the owner, 2027-01-01): each next track probes the listener. A track held longer than his usual skip pulls
// the choice among prepared options toward its sound, one left faster pushes it away; the sound likeness comes from
// the worker (sound_near), and it outweighs the labels.
async function testNextPickProbesBySound(){
  const page=gestureHarness(); await page.start();
  const choose=(held,left)=>{
    page.run(`moodReactions.length=0; previewNext=null; cur=tracks[0]; q=[];
      for(const id of ['x','y']) moodTracks.set('m-'+id,{queue_id:'m-'+id,videoId:id,title:'T '+id,artists:'Same'});
      exploration=[{...tracks[1],queue_id:-2,artists:'Same',sound_near:{x:.4,y:-.1}},
                   {...tracks[2],queue_id:-3,artists:'Same',sound_near:{x:-.1,y:.4}}];
      for(const [id,ms] of [['${left}',700],['${held}',900],['${left}',800],['${held}',2600]])
        rememberMood({queue_id:'m-'+id,kind:'early',manual_switch:true,reaction_ms:ms});`);
    return page.run('exploratoryChoice(cur).videoId');
  };
  assert.equal(choose('x','y'),'b','Held longer on x: the option that sounds like x');
  assert.equal(choose('y','x'),'c','Held longer on y: the option that sounds like y');
  // The same holds, with the likeness only on the played track's side (it came from an earlier answer).
  page.run(`moodReactions.length=0; previewNext=null;
    moodTracks.set('m-x',{queue_id:'m-x',videoId:'x',artists:'Same',sound_near:{b:-.2,c:.5}});
    exploration=[{...tracks[1],queue_id:-2,artists:'Same'},{...tracks[2],queue_id:-3,artists:'Same'}];
    rememberMood({queue_id:'m-x',kind:'end'})`);
  assert.equal(page.run('exploratoryChoice(cur).videoId'),'c','The second option wins only by the likeness the played track carries');

  // The skip steers at once: at the press it is remembered, before the next track takes over and the one after it
  // is chosen; taken back, it teaches nothing; committed, it is not counted twice.
  const skip=gestureHarness(); await skip.start();
  skip.run('moodReactions.length=0'); skip.tick(1500);
  skip.run('altx()');
  assert.equal(skip.run('moodReactions.length'),1,'The skip is remembered at the press');
  assert.equal(skip.run("moodReactions[0].track.videoId"),'a');
  skip.run('altx()');   // a quick second press takes the skip back
  assert.equal(skip.run('moodReactions.length'),0,'A skip taken back teaches nothing');
  skip.tick(1500); skip.run('altx()'); skip.tick(300); await skip.run('eventDelivery');
  assert.equal(skip.run('moodReactions.length'),1,'A committed skip is counted once');
  assert.equal(skip.events().filter(e=>e.kind==='early').every(e=>!('moodTaken' in e)),true,'The worker never sees the mark');
}

// Issue #100: a skip keeps the track playing until the next one sounds. With nothing to switch to, the track goes on
// and the window says that the next one is not ready; it stops the moment the next track fires 'playing'.
// A raise likes the track that sounds (#319). While a skip waits for the next track to sound (issue #100), that is the
// track left, at its own position, even once the next one is named; the moment becomes the next track's when it sounds.
async function testVolumeMomentFollowsTheSkippedTrackThatPlaysOn(){
  const p=gestureHarness();
  p.run("var silentFile=id=>{ B.local.files.get(id).play=function(){ this.paused=false; return Promise.resolve() } }");
  await p.start();
  const moment=()=>JSON.parse(p.run('JSON.stringify(volumeMoment())'));
  assert.deepEqual([moment().videoId,moment().queue_id,moment().playing],['a','q-a',true]);
  p.run("var left=X.audio; silentFile('b'); command({cmd:'next'})"); await settle();
  assert.deepEqual([p.run('cur.videoId'),p.run('left.paused')],['b',false],
    'The next track is named, and the track left plays on');
  p.run('left.currentTime=95');
  const during=moment();
  assert.deepEqual([during.videoId,during.queue_id,during.pos,during.playing],['a','q-a',95,true],
    'A raise now likes the track that is heard, at its own position, not the named one that has not sounded');
  assert.equal(p.run('volumeSounding()'),true,'and the owner hears that music sounds');
  p.run("B.local.files.get('b').listeners.playing()"); await settle();
  const after=moment();
  assert.deepEqual([after.videoId,after.queue_id,after.playing,p.run('left.paused')],['b','q-b',true,true],
    'When the next track sounds, the moment is its own and the track left has stopped');
}
// Issue #392: /api/next carries the tracks this page played last, and it does not wait for a slow event chain.
async function testNextCarriesWhatPlayed(){
  const p=gestureHarness(); await p.start();
  p.run(`var nextAsks=[]; api=(url,body)=>{ calls.push({url,body});
    if(url==='/api/event') return new Promise(()=>{});   // a busy worker: the event chain does not answer
    if(url.startsWith('/api/next')) nextAsks.push(url);
    return Promise.resolve([]) }`);
  p.run("command({cmd:'next'})"); await settle();
  assert.equal(p.run('cur.videoId'),'b');
  p.run('nextAsks.length=0; refill()'); await settle();
  assert.equal(p.run('nextAsks.length'),0,'It waits a moment for the events');
  p.tick(1000); await settle();
  assert.deepEqual(p.run('JSON.stringify(nextAsks)'),JSON.stringify(['/api/next?view=1&explore=1&recent=a&v=b']),
    'then asks without them, naming what played and leaving out the current track');
  p.run("command({cmd:'next'})"); await settle(); p.tick(1000); await settle();
  assert.equal(p.run('cur.videoId'),'c');
  assert(p.run("nextAsks.at(-1).includes('&recent=a,b&v=c')"),'The list grows with each track');
  p.run("for(let i=0;i<40;i++) notePlayed({videoId:'x'+i}); notePlayed({videoId:'x5'})");
  assert.equal(p.run('recentPlayed.length'),30,'It keeps the last 30');
  assert.equal(p.run('recentPlayed.at(-1)'),'x5','A track played again moves to the end');
  p.run(`var handed=LIVE.handover(); poll=async()=>{}; recentPlayed.length=0; liveAdopt(handed)`);
  assert.equal(p.run('recentPlayed.length'),30,'A page replaced in place keeps the list');
}
// Issue #478: a skim through the options while a slow answer was on its way played what that answer then offered, and
// the next skip waited for the worker. The page names the spares it holds beyond its options, and the worker leaves
// them out, so an answer brings tracks the page does not have yet; the options on show are not named.
async function testNextNamesTheSparesHeld(){
  const p=gestureHarness(); await p.start();
  p.run(`var nextAsks=[], track=id=>({queue_id:-Math.random(),videoId:id,title:'Song '+id,artists:'Artist',audio_url:'/audio/'+id});
    api=(url,body)=>{ calls.push({url,body});
      if(url.startsWith('/api/next')){ nextAsks.push(url); return nextAsks.length===1?Promise.resolve({single_next:true,discovery_reserve:2,
        tracks:[track('n1')],exploration:[track('e1'),track('e2')],spare:[track('s1'),track('s2'),track('s3')]}):new Promise(()=>{}) }
      return Promise.resolve({}) }`);
  const ask=async()=>{ p.run('refillPending=null; refill()'); await settle(); p.tick(1000); await settle();
    return new URL('http://x'+p.run('nextAsks.at(-1)')).searchParams };
  p.run('q=[]; exploration=[]; refill()'); await settle(); p.tick(1000); await settle();
  assert.equal(p.run('nextAsks.length'),1);
  // A track listened to, with options left: the same ask each time, so the worker's options do not reshuffle.
  const calm=await ask(), again=await ask();
  assert.equal(calm.get('held'),null,'No spares named while listening: '+calm);
  assert.equal(String(calm),String(again),'Two asks with nothing played in between are the same');
  // A skim: two tracks started within 20 s. The spares beyond the options, in order, are named.
  p.run("notePlayed({videoId:'p1'})");
  assert.deepEqual((await ask()).get('held').split(','),['s1','s2','s3'],'A skim names the spares held');
  p.run("previewNext={anchor:queueKey(cur),videoId:'s2'}");
  assert.deepEqual((await ask()).get('held').split(','),['s1','s3'],'The spare on show as next is not named');
  p.run('previewNext=null'); p.tick(21000);
  assert.equal((await ask()).get('held'),null,'A skim ends 20 s after its second start');
  // Nearly out (fewer than three queued or options left), the spares are named without a skim.
  p.run("exploration=exploration.slice(0,1)");   // e2 is no option now, only a spare
  assert.deepEqual((await ask()).get('held').split(','),['e2','s1','s2','s3'],'Nearly out names them too');
  p.run('nextTrack("early")'); await settle();
  const played=p.run('cur.videoId'), after=(await ask()).get('held')||'';
  assert(!after.split(',').includes(played),'A track played is no spare');
  assert(!after.split(',').some(id=>['n1','e1'].includes(id)),'nor is an option on show: '+after);
}
// Issue #441: a burst of quick skips used every option of the worker's last answer, and the next skip waited 15-20 s
// for a busy worker while the track left played on. The worker now sends spares, the next best options after the
// answer's own; the page takes one at once when the answer is used up, never while an option of it is left.
async function testSkipBurstTakesASpare(){
  const p=gestureHarness(); await p.start();
  p.run(`var nextAsks=0, track=id=>({queue_id:-Math.random(),videoId:id,title:'Song '+id,artists:'Artist',audio_url:'/audio/'+id});
    api=(url,body)=>{ calls.push({url,body});
      if(url.startsWith('/api/next')){ nextAsks++; return nextAsks===1?Promise.resolve({single_next:true,discovery_reserve:2,
        tracks:[track('n1')],exploration:[track('e1'),track('e2')],spare:[track('s1'),track('s2')]}):new Promise(()=>{}) }
      return Promise.resolve({}) }`);
  p.run('q=[]; exploration=[]; refill()'); await settle(); p.tick(1000); await settle();
  assert.equal(p.run('nextAsks'),1);
  assert.deepEqual(JSON.parse(p.run('JSON.stringify(spareOptions.map(t=>t.videoId))')),['n1','e1','e2','s1','s2']);
  const skip=async()=>{ p.run('nextTrack("early")'); await settle() };
  const seen=[];
  for(let i=0;i<4;i++){ await skip(); seen.push(p.run('cur?.videoId'));
    // With two options left the page holds the first two spares as well, so a third and fourth quick skip sound at
    // once; the track being loaded holds the same list (primeList).
    if(i===0) assert.deepEqual(JSON.parse(p.run("JSON.stringify(['s1','s2'].filter(id=>B.local.files.has(id)))")),['s1','s2'],'The spares are held a skip ahead');
  }
  assert.equal(p.run('visibleQueue()[0]?.videoId'),'s2','The next spare is on show');
  // A page swapped in place keeps the spares, so the spare on show still plays (H1).
  p.run('var handed=LIVE.handover(); poll=async()=>{}; spareOptions.length=0; liveAdopt(handed)');
  assert.equal(p.run('visibleQueue()[0]?.videoId'),'s2','A swapped page shows the same spare');
  await skip(); seen.push(p.run('cur?.videoId'));
  assert.equal(seen[0],'n1','The answer\'s own track first');
  assert.deepEqual(new Set(seen.slice(1,3)),new Set(['e1','e2']),'then its options, chosen as before');
  assert.deepEqual(seen.slice(3),['s1','s2'],'and only then the spares, in the worker\'s order, without waiting for an answer');
  assert.equal(p.run('trackWait'),null,'Nothing waits for the worker');
  await skip();
  assert.equal(p.run('cur?.videoId'),'s2','With every spare played the skip waits for the worker, as before');
  assert.notEqual(p.run('trackWait'),null);
  // A spare never comes back once played, also from an older answer, and a guest page has none.
  assert.equal(p.run("usableSpares(null).length"),0);
  p.run("keepSpares([track('s1'),track('s3')])");
  assert.deepEqual(JSON.parse(p.run('JSON.stringify(usableSpares(null).map(t=>t.videoId))')),['s3']);
  // The spare on show stays the one that plays (H1), and a spare whose file failed is never chosen.
  p.run("keepSpares([track('s4'),track('s5')])");
  assert.equal(p.run('exploratoryChoice(cur)?.videoId'),'s4','The worker\'s first spare');
  p.run("previewNext={anchor:queueKey(cur),videoId:'s5'}");
  assert.equal(p.run('exploratoryChoice(cur)?.videoId'),'s5','The spare on show stays');
  p.run("B.local.files.set('s5',{preloadFailed:true})");
  assert.equal(p.run('exploratoryChoice(cur)?.videoId'),'s4','A spare whose file failed is passed over');
  p.run("B.local.files.delete('s5')");
}
// Issue #346: a paused preload element loses its bytes in the browser, and a started track then sounded for a second
// and waited for the rest behind the page's own requests. The page fetches every prepared track whole, one at a time,
// plays it from a blob: URL. A track to start that is not held yet plays at once from the worker's address (#379).
async function testTracksPlayFromMemory(){
  function page(){
    const fetches=[], made=[], revoked=[];
    const fetch=(url,options={})=>{
      if(!String(url).startsWith('/audio/')) return Promise.resolve({ok:false,status:404,json:async()=>({})});
      return new Promise((resolve,reject)=>{
        const f={url:String(url),aborted:false,done:false,
          // size: the Content-Length the worker sends; body: the bytes that came.
          answer(size=3500000,{status=200,body=size}={}){ f.done=true; resolve({ok:status<400,status,
            headers:{get:k=>k==='Content-Length'?String(size):null},blob:async()=>({size:body})}) }};
        options.signal?.addEventListener('abort',()=>{ f.aborted=true; reject(Object.assign(new Error('aborted'),{name:'AbortError'})) });
        fetches.push(f);
      });
    };
    const HeldURL=class extends URL{
      static createObjectURL(){ const u='blob:held/'+(made.length+1); made.push(u); return u }
      static revokeObjectURL(u){ revoked.push(u) }
    };
    const p=gestureHarness('',null,{fetch,AbortController,URL:HeldURL});
    p.fetches=fetches; p.made=made; p.revoked=revoked;
    p.asked=()=>fetches.map(f=>f.url.slice(7));
    p.open=()=>fetches.filter(f=>!f.done&&!f.aborted).map(f=>f.url.slice(7));
    p.answer=async(id,...a)=>{ fetches.find(f=>f.url==='/audio/'+id&&!f.done&&!f.aborted).answer(...a); await drain() };
    p.file=id=>p.run(`(()=>{ const a=B.local.files.get(${JSON.stringify(id)}); return a&&JSON.stringify({src:a.src??null,held:!!a.held,
      streaming:!!a.streaming,paused:a.paused,wantPlay:!!a.wantPlay}) })()`);
    p.f=id=>JSON.parse(p.file(id)??'null');
    return p;
  }

  // (1) A track to start that is not held plays at once from the worker's address (#379); the others are fetched
  // whole, one at a time.
  const p=page(); p.run('exploration=null');
  await p.run('play()'); await drain();
  assert.deepEqual(p.f('a'),{src:'/audio/a',held:false,streaming:true,paused:false,wantPlay:false},'It starts at once');
  assert.equal(p.run('started'),true); assert.equal(p.run('cur.videoId'),'a');
  assert.deepEqual(p.asked(),['b'],'It is not fetched whole: the next prepared track is');
  await p.answer('b'); assert.deepEqual(p.open(),['c']);
  await p.answer('c'); assert.deepEqual(p.open(),['d']);
  await p.answer('d'); assert.deepEqual(p.open(),[]);
  assert.equal(p.run("bufferedFile(tracks[1])"),true,'A held track counts as ready');
  p.run("B.local.files.get('b').held=false; B.local.files.get('b').readyState=4");
  assert.equal(p.run("bufferedFile(tracks[1])"),false,'readyState alone does not: the browser may have dropped the bytes');
  p.run("B.local.files.get('b').held=true");

  // (2) A skip to a held track asks nothing of the network and starts at once.
  p.run("X.audio.currentTime=30; X.audio.listeners.timeupdate(); var left=X.audio; command({cmd:'next'})"); await settle();
  assert.equal(p.run('cur.videoId'),'b');
  assert.deepEqual(p.f('b'),{src:'blob:held/1',held:true,streaming:false,paused:false,wantPlay:false});
  assert.equal(p.run('left.paused'),true,'The track left stops when the next one sounds');
  assert.deepEqual(p.asked(),['b','c','d'],'No audio request at the skip');
  assert.equal(p.run('X.audio.currentTime'),0);
  p.run('B.local.prime([cur])');
  assert(!p.revoked.includes('blob:held/1'),'The playing track keeps its memory');

  // (3) A skip to a track whose bytes are still on their way starts it at once from the worker's address, and its
  // whole-file fetch stops (#379): waiting for it made a skip take seconds while the worker was busy.
  const w=page(); w.run('exploration=null');
  await w.run('play()'); await drain();
  assert.deepEqual(w.open(),['b']);
  w.run("X.audio.currentTime=30; X.audio.listeners.timeupdate(); var left=X.audio; command({cmd:'next'})"); await settle();
  assert.equal(w.run('cur.videoId'),'b');
  assert.deepEqual(w.f('b'),{src:'/audio/b',held:false,streaming:true,paused:false,wantPlay:false},'The skip switches at once');
  assert.equal(w.run('left.paused'),true,'The track left stops as the next one sounds');
  assert.equal(w.fetches.find(f=>f.url==='/audio/b').aborted,true,'Its whole-file fetch stops');
  assert.deepEqual(w.open(),['c'],'and the next prepared track is fetched');
  assert.equal(w.f('b').src,'/audio/b','A late answer does not change the playing track\'s source (H9)');

  // (3b) Until a track that streams has sounded, no other track is fetched and the fetches on their way stop: they took
  // the browser's connections from the one track the listener waits for, and a skip took 2.7 s (#453). They come
  // again once it sounds.
  const v=page(); v.run('exploration=null');
  await v.run('play()'); await drain();
  await v.answer('b'); assert.deepEqual(v.open(),['c']);
  v.run("var quietB=B.local.files.get('b'); quietB.held=false; quietB.holdUrl='/audio/b'; quietB.removeAttribute?.('src'); quietB.src=null;");
  v.run("quietB.play=function(){ this.paused=false; return Promise.resolve() }");   // it does not sound yet
  v.run("X.audio.currentTime=30; X.audio.listeners.timeupdate(); command({cmd:'next'})"); await settle();
  assert.equal(v.run('cur.videoId'),'b'); assert.equal(v.f('b').streaming,true);
  assert.equal(v.fetches.find(f=>f.url==='/audio/c').aborted,true,'The fetch on its way stops');
  assert.deepEqual(v.open(),[],'and nothing else is fetched while the skip waits for its track to sound');
  v.run('B.local.pump()'); assert.deepEqual(v.open(),[],'not even when asked');
  v.run('quietB.listeners.playing()'); await drain();
  assert.deepEqual(v.open(),['c'],'Once it sounds, the next track is fetched again');
  // A stream that hangs has the network to itself for 3 s only: the page then holds the next track, which the stuck
  // watch plays (#98), so the music never stops for good.
  const hung=page(); hung.run('exploration=null');
  await hung.run('play()'); await drain();
  await hung.answer('b');
  hung.run("var hungB=B.local.files.get('b'); hungB.held=false; hungB.src=null; hungB.play=function(){ this.paused=false; return Promise.resolve() }");
  hung.run("X.audio.currentTime=30; X.audio.listeners.timeupdate(); command({cmd:'next'})"); await settle();
  assert.deepEqual(hung.open(),[]);
  hung.tick(1000); await drain();
  // A page that takes the stream over (liveAdopt) has no timer of its own: its pump() sets one for the time left.
  hung.run('clearTimeout(B.local.streamTimer); B.local.pump()');
  hung.tick(1900); await drain(); assert.deepEqual(hung.open(),[]);
  hung.tick(200); await drain(); assert.deepEqual(hung.open(),['c'],'After 3 s the next track is fetched again');
  await hung.answer('c');
  hung.tick(8000); await settle();
  assert.equal(hung.run('cur.videoId'),'c','and the stuck watch plays it');

  // (4) The next track on show does not wait behind a later track's fetch: that one stops and comes again later.
  const u=page(); u.run('exploration=null');
  await u.run('play()'); await drain(); await u.answer('b');
  assert.deepEqual(u.open(),['c']);
  u.run("q=[tracks[3],tracks[2]]; primeQueue()"); await drain();
  assert.equal(u.fetches.find(f=>f.url==='/audio/c').aborted,true,'The later track\'s fetch gives way');
  assert.deepEqual(u.open(),['d'],'to the next track on show');
  await u.answer('d'); assert.deepEqual(u.open(),['c'],'which comes again after it');
  u.run("exploration=[tracks[1]]; q=[tracks[3],tracks[2]]; primeQueue()"); await drain();
  assert.deepEqual(u.open(),['c'],'A track further down does not stop a fetch');

  // (5) A track no longer prepared: its fetch stops and its memory is let go.
  u.run("q=[]; exploration=null; B.local.prime([cur])");
  assert.equal(u.fetches.filter(f=>f.url==='/audio/c').at(-1).aborted,true,'A dropped track\'s fetch is aborted');
  assert.equal(u.run("B.local.files.has('c')"),false);
  const heldD=u.made.at(-1);
  assert(u.revoked.includes(heldD),'A dropped held track lets its memory go');

  // (6) The worker does not answer the whole file: the track plays from the worker's address, as before #346, and a
  // failure there reads as before (H2). A file over the cap is not held either.
  const s=page(); s.run('exploration=null');
  await s.run('play()'); await drain();
  await s.answer('b',3500000,{body:1000000});
  assert.deepEqual(s.f('b'),{src:'/audio/b',held:false,streaming:true,paused:true,wantPlay:false},'A cut answer is not played from memory');
  await s.answer('c',0,{status:503});
  assert.equal(s.f('c').src,'/audio/c','A refused fetch leaves the track to the worker\'s address');
  await s.answer('d',200*1024*1024);
  assert.equal(s.f('d').src,'/audio/d','A file over the cap streams');
  assert.equal(s.made.length,0);
  // A track that failed is made afresh when it is chosen again, and starts at once.
  s.run("var failedD=B.local.files.get('d'); failedD.preloadFailed=true; q=[tracks[3]]; var left=X.audio; command({cmd:'next'})"); await settle();
  assert.equal(s.run('cur.videoId'),'d');
  assert.equal(s.run("B.local.files.get('d')!==failedD"),true,'A failed track is made afresh when chosen');
  assert.equal(s.f('d').paused,false);

  // (7) A newer page generation fetches what is not held yet; the older page's answer changes nothing.
  const r=page(); r.run('exploration=null');
  await r.run('play()'); await drain();
  assert.deepEqual(r.open(),['b']);
  r.run(`var handed=LIVE.handover(); poll=async()=>{}; liveAdopt(handed)`); await drain();
  assert.equal(r.fetches.filter(f=>f.url==='/audio/b')[0].aborted,true,'The older page\'s fetch stops with it');
  assert.equal(r.fetches.filter(f=>f.url==='/audio/b').length,2,'The newer page fetches it itself');
  assert.equal(r.dom.get('startbtn').hidden,true,'The playing track needs no Play button after the swap');
  assert.equal(r.f('a').src,'/audio/a','and keeps its source (H9)');
  r.fetches.filter(f=>f.url==='/audio/b')[1].answer(); await drain();
  assert.equal(r.f('b').held,true);
  r.run('LIVE.alive=()=>false'); await r.answer('c'); r.run('LIVE.alive=()=>true');
  assert.equal(r.f('c').src,null,'A retired generation touches no element (#93)');

  // (7b) An older page (#363) handed over a track waiting for its bytes: the newer page starts it at once (#379).
  const h=page(); h.run('exploration=null');
  await h.run('play()'); await drain();
  h.run(`var waitingA=B.local.files.get('a'); waitingA.pause(); waitingA.streaming=false; waitingA.removeAttribute('src');
    waitingA.wantPlay=true; var handed=LIVE.handover(); poll=async()=>{}; liveAdopt(handed)`); await drain();
  assert.deepEqual(h.f('a'),{src:'/audio/a',held:false,streaming:true,paused:false,wantPlay:false},'It plays after the swap');
  assert.equal(h.dom.get('startbtn').hidden,true,'with no Play button');
  assert.equal(h.run('stuckTimer!==null'),true,'and its start is watched again (#98)');
  assert.equal(h.fetches.filter(f=>f.url==='/audio/a').length,0,'It is not fetched only to be stopped');

  // (7c) After a skip the new next track on show is fetched before the rest of the queue.
  const n=page(); n.run('exploration=null');
  await n.run('play()'); await drain(); await n.answer('b');
  assert.deepEqual(n.open(),['c']);
  n.run("q=[tracks[1],tracks[3],tracks[2]]; command({cmd:'next'})"); await settle();
  assert.equal(n.run('cur.videoId'),'b');
  assert.equal(n.fetches.filter(f=>f.url==='/audio/c').at(-1).aborted,true,'The fetch of a track further down gives way');
  assert.deepEqual(n.open(),['d'],'to the new next track on show');
  // A top that flips back and forth does not keep restarting the fetch that began for it.
  n.run("q=[tracks[2],tracks[3]]; primeQueue()"); await drain();
  n.run("q=[tracks[3],tracks[2]]; primeQueue()"); await drain();
  n.run("q=[tracks[2],tracks[3]]; primeQueue()"); await drain();
  assert.equal(n.fetches.filter(f=>f.url==='/audio/d').length,1,'The fetch of the next on show is not restarted');
  assert.deepEqual(n.open(),['d']);
  await n.answer('d'); assert.deepEqual(n.open(),['c'],'and the new next on show follows it');

  // (8) An emergency pause: the bytes of a prepared track coming in start nothing, and Resume plays the track.
  const e=page(); e.run('exploration=null');
  await e.run('play()'); await drain();
  e.run('emergencyPause()');
  await e.answer('b');
  assert.equal(e.f('a').paused,true,'The bytes coming in do not start a paused player');
  assert.equal(e.f('b').paused,true);
  await e.run('resumePlayback()'); await drain();
  assert.equal(e.f('a').paused,false,'Resume plays the track');

  // (9) Past 512 MiB held in all, a further file plays from the worker's address.
  const m=page(); m.run('exploration=null');
  await m.run('play()'); await drain();
  m.run(`var more=['e','f','g'].map(id=>({queue_id:'q-'+id,videoId:id,title:'Song '+id,artists:'Artist',audio_url:'/audio/'+id}));
    B.local.prime([cur,...q,...more])`);
  for(const id of ['b','c','d','e','f']){ await drain(); await m.answer(id,96*1024*1024) }
  await drain(); await m.answer('g',96*1024*1024);
  assert.deepEqual(['b','c','d','e','f'].map(id=>m.f(id).held),[true,true,true,true,true]);
  assert.equal(m.f('g').streaming,true,'The sixth file of 96 MiB is over the budget and streams');

  // (10) One track on show, picked from the options: it is fetched right after the current track, before the queue
  // and the other options (#379), so a skip finds it held.
  const o=page();
  o.run("selection={single_next:true,selection_trust:70,selection_depth:1,selection_metrics:{}}; q=[tracks[0]]; exploration=null");
  await o.run('play()'); await drain();
  o.run("exploration=[tracks[1],tracks[2],tracks[3]].map(t=>({...t})); previewNext={anchor:'q-a',videoId:'d'}; primeQueue()"); await drain();
  assert.equal(o.run('visibleQueue()[0].videoId'),'d');
  assert.deepEqual(o.asked(),['d'],'The track on show is fetched first');
  await o.answer('d');
  o.run("var left=X.audio; command({cmd:'next'})"); await settle();
  assert.equal(o.run('cur.videoId'),'d'); assert.equal(o.f('d').held,true);
  assert.equal(o.f('d').paused,false,'The skip finds it held and starts it at once');

  // (11) A track end goes into a next file that is awake (#452): a file paused for minutes took 0.2-0.7 s to sound.
  // Three seconds before the end the next held file plays at -80 dB and pauses at its start once it sounds.
  const wk=page(); wk.run('exploration=null');
  await wk.run('play()'); await drain(); await wk.answer('b');
  wk.run("var nb=B.local.files.get('b'), plays=[]; const realPlay=nb.play; nb.play=function(){ plays.push(this.volume); this.currentTime=0.05; return realPlay.call(this) }");
  wk.run('X.audio.currentTime=96; X.audio.listeners.timeupdate()');
  assert.deepEqual(JSON.parse(wk.run('JSON.stringify(plays)')),[],'Not yet four seconds before the end');
  wk.run('X.audio.currentTime=97.5; X.audio.listeners.timeupdate(); X.audio.listeners.timeupdate()');
  assert.deepEqual(JSON.parse(wk.run('JSON.stringify(plays)')),[1e-4],'Under three seconds before the end it plays once, unheard');
  assert.deepEqual(JSON.parse(wk.run('JSON.stringify([nb.paused,nb.volume===gainLinear(),nb.currentTime,!!nb.warming])')),[true,true,0,false],'and waits at its start, at the gain');
  assert.equal(wk.run('cur.videoId'),'a','The current track plays on');
  assert.equal(wk.run('soundingTrack?.videoId'),'a','The volume owner hears only the current track');
  wk.run('X.audio.currentTime=100; X.audio.listeners.ended()'); await settle();
  assert.equal(wk.run('cur.videoId'),'b'); assert.deepEqual(JSON.parse(wk.run('JSON.stringify([nb.paused,nb.volume===gainLinear()])')),[false,true],'At the end it starts, heard');
  assert.equal(wk.run('started'),true);
  // A track end before the waking file sounded: it plays for real, heard, and is not paused when it sounds.
  const wh=page(); wh.run('exploration=null');
  await wh.run('play()'); await drain(); await wh.answer('b');
  wh.run("var hb=B.local.files.get('b'); hb.play=function(){ this.paused=false; return Promise.resolve() }");
  wh.run('X.audio.currentTime=98; X.audio.listeners.timeupdate()');
  assert.deepEqual(JSON.parse(wh.run('JSON.stringify([hb.paused,hb.volume,!!hb.warming])')),[false,1e-4,true],'It is waking');
  wh.run('applyGain(-6)');
  assert.equal(wh.run('hb.volume'),1e-4,'A new gain leaves a waking file unheard');
  assert.equal(wh.run('LIVE.handover()'),null,'A newer page waits until it is awake: older code would play it unheard');
  wh.run('X.audio.currentTime=100; X.audio.listeners.ended()'); await settle();
  assert.equal(wh.run('cur.videoId'),'b'); assert.deepEqual(JSON.parse(wh.run('JSON.stringify([hb.volume===gainLinear(),hb.volume<1,!!hb.warming])')),[true,true,false],'The end makes it heard, at the new gain');
  wh.run('hb.listeners.playing()');
  assert.deepEqual(JSON.parse(wh.run('JSON.stringify([hb.paused,started])')),[false,true],'and its sound starts the track rather than pausing it');
  wh.tick(2000);
  assert.deepEqual(JSON.parse(wh.run('JSON.stringify([hb.paused,hb.volume===gainLinear(),started])')),[false,true,true],
    'The waking timer leaves a track that plays for real alone');
  // A replay after an undo wakes the next file again; a file held only in the last seconds still wakes.
  wk.run('nb.warmedNext=true; B.local.load(cur)');
  assert.equal(wk.run('nb.warmedNext'),false,'Loading a track again lets it wake its next file');
  // A file that never sounds stops waking after 2 s.
  const wn=page(); wn.run('exploration=null');
  await wn.run('play()'); await drain(); await wn.answer('b');
  wn.run("var never=B.local.files.get('b'); never.play=function(){ this.paused=false; return Promise.resolve() }");
  wn.run('X.audio.currentTime=98; X.audio.listeners.timeupdate()');
  assert.equal(wn.run('!!never.warming'),true);
  wn.tick(2000);
  assert.deepEqual(JSON.parse(wn.run('JSON.stringify([!!never.warming,never.paused,never.volume===gainLinear()])')),[false,true,true]);
  // A next file held only in the last three seconds still wakes.
  const wl=page(); wl.run('exploration=null');
  await wl.run('play()'); await drain();
  wl.run('X.audio.currentTime=98; X.audio.listeners.timeupdate()');
  await wl.answer('b');
  wl.run("var late=B.local.files.get('b'), latePlays=0; const lp=late.play; late.play=function(){ latePlays++; return lp.call(this) }");
  wl.run('X.audio.currentTime=98.5; X.audio.listeners.timeupdate()');
  assert.equal(wl.run('latePlays'),1,'A file held in the last seconds still wakes');
  // A track that is not held does not wake: it would begin loading.
  const ws=page(); ws.run('exploration=null');
  await ws.run('play()'); await drain();
  ws.run("var sb=B.local.files.get('b'), sbPlays=0; if(sb) sb.play=function(){ sbPlays++; return Promise.resolve() }");
  ws.run('X.audio.currentTime=98; X.audio.listeners.timeupdate()');
  assert.equal(ws.run('sbPlays'),0);

  // (12) A held file still took 0.3-0.5 s from play() to 'playing' on the live player, so every track end had that
  // silence (#452). The page measures it at each start of a held file and starts the next track that much (plus
  // 50 ms) before the current one ends; the ending track plays on until the next one sounds, as in a skip (#100).
  function ending(){
    const e=page(); e.run('exploration=null');
    e.run(`var timings=[]; const sb=navigator.sendBeacon;
      navigator.sendBeacon=(url,body)=>{ if(url==='/api/start-timing'&&JSON.parse(body).kind!=='frames') timings.push(JSON.parse(body)); return sb(url,body) }`);
    return e;
  }
  const silent=`function(){ this.paused=false; return Promise.resolve() }`;
  const el=ending();
  await el.run('play()'); await drain(); await el.answer('b'); await el.answer('c');
  assert.equal(el.run('endLeadMs()'),0,'A page that has not started a held file yet does not start early');
  el.run(`var eb=B.local.files.get('b'); eb.play=${silent}`);
  el.run('X.audio.currentTime=99.5; X.audio.listeners.timeupdate()');
  el.tick(5000);
  assert.equal(el.run('cur.videoId'),'a','Without a measure the track plays to its end');
  el.run('X.audio.currentTime=100; X.audio.listeners.ended()'); await settle();
  assert.equal(el.run('cur.videoId'),'b');
  el.tick(400); el.run('eb.listeners.playing()');
  assert.deepEqual(JSON.parse(el.run('JSON.stringify(startLatencies)')),[400],'The held file took 400 ms to sound');
  assert.equal(el.run('endLeadMs()'),450);
  el.run(`var ec=B.local.files.get('c'); ec.play=${silent}`);
  el.run('eb.currentTime=97; eb.listeners.timeupdate()');
  el.tick(2000);
  assert.equal(el.run('cur.videoId'),'b','Three seconds before the end it does not start yet');
  el.run('eb.currentTime=98.9; eb.listeners.timeupdate(); eb.listeners.timeupdate()');
  el.run('eb.currentTime=99.55'); el.tick(649);
  assert.equal(el.run('cur.videoId'),'b','Not before 450 ms before the end');
  el.tick(1);
  assert.equal(el.run('cur.videoId'),'c','450 ms before the end the next track starts');
  assert.deepEqual(JSON.parse(el.run('JSON.stringify([ec.paused,eb.paused,handoff?.kind,handoff?.audio===eb])')),[false,false,'end',true],
    'and the ending track plays on while it loads');
  el.tick(450); el.run('ec.listeners.playing()');
  assert.deepEqual(JSON.parse(el.run('JSON.stringify([eb.paused,!!handoff,started])')),[true,false,true],'It stops when the next one sounds');
  const endTiming=JSON.parse(el.run("JSON.stringify(timings.filter(t=>t.cause==='end').at(-1))"));
  assert.equal(endTiming.silence_ms,0,'and the end records no silence');
  assert.deepEqual(JSON.parse(el.run('JSON.stringify(startLatencies)')),[400,450],'Its own start is measured too');
  await drain();
  const earlyEnd=el.events().filter(e=>e.kind==='end'&&e.videoId==='b').at(-1);
  assert.equal(earlyEnd.pos,100,'The track that ended early is reported at its end');
  assert.equal(earlyEnd.played.at(-1)[1],100,'and heard to its end, so the worker keeps it as a full listen');
  el.run('cancelAltxTransition(); var handedLead=LIVE.handover(); poll=async()=>{}; startLatencies.length=0; liveAdopt(handedLead)');
  assert.deepEqual(JSON.parse(el.run('JSON.stringify(startLatencies)')),[400,450],'A newer page keeps the measure');
  // A position moved back after the timer was set waits for the end again; a skip first leaves the timer nothing.
  const eback=ending();
  await eback.run('play()'); await drain(); await eback.answer('b'); await eback.answer('c');
  eback.run('startLatencies.push(400)');
  eback.run('X.audio.currentTime=98.9; X.audio.listeners.timeupdate(); X.audio.currentTime=50'); eback.tick(700);
  assert.equal(eback.run('cur.videoId'),'a','A track moved back does not end early');
  eback.run('X.audio.currentTime=99.2; X.audio.listeners.timeupdate()'); eback.run('X.audio.currentTime=99.6'); eback.tick(400);
  assert.equal(eback.run('cur.videoId'),'b','It starts the next track early at its new end');
  const eskip=ending();
  await eskip.run('play()'); await drain(); await eskip.answer('b'); await eskip.answer('c');
  eskip.run('startLatencies.push(400)');
  eskip.run('var ea=X.audio; X.audio.currentTime=98.9; X.audio.listeners.timeupdate()');
  eskip.run("command({cmd:'next'})"); await settle();
  assert.equal(eskip.run('cur.videoId'),'b');
  eskip.tick(2000);
  assert.equal(eskip.run('cur.videoId'),'b','The timer of a track skipped away does nothing');
  // A skip undone in the last second lets the track end early after all; so does a newer page taking over.
  const eundo=ending();
  await eundo.run('play()'); await drain(); await eundo.answer('b'); await eundo.answer('c');
  eundo.run('startLatencies.push(400)');
  eundo.run(`var ua=X.audio; B.local.files.get('b').play=${silent}; ua.currentTime=98.9; ua.listeners.timeupdate()`);
  eundo.tick(600); eundo.run("altx({cmd:'altx'})");
  eundo.tick(100);
  assert.equal(eundo.run('ua.endLead'),null,'The timer that found a skip pending is cleared');
  eundo.run('cancelAltxTransition(); restoreAltx()'); await settle();
  assert.deepEqual(JSON.parse(eundo.run('JSON.stringify([cur.videoId,X.audio===ua,!!handoff])')),['a',true,false],'The undo returns to the ending track');
  {
    eundo.run('ua.paused=false; ua.currentTime=99.2; ua.listeners.timeupdate(); ua.currentTime=99.6'); eundo.tick(400);
    assert.equal(eundo.run('cur.videoId'),'b','After the undo the track still ends early');
  }
  const eswap=ending();
  await eswap.run('play()'); await drain(); await eswap.answer('b'); await eswap.answer('c');
  eswap.run('startLatencies.push(400)');
  eswap.run('var sa=X.audio; sa.currentTime=98.9; sa.listeners.timeupdate()');
  assert.notEqual(eswap.run('sa.endLead'),null);
  // The live host clears the older page's timers as it retires it (retire()); here that is done by hand.
  eswap.run('cancelAltxTransition(); clearTimeout(sa.endLead); var handedEnd=LIVE.handover(); poll=async()=>{}; liveAdopt(handedEnd)');
  assert.equal(eswap.run('sa.endLead'),null,'A newer page sets its own timer');
  eswap.run('sa.listeners.timeupdate(); sa.currentTime=99.6'); eswap.tick(700);
  assert.equal(eswap.run('cur.videoId'),'b','and ends the track early');
  // A stall at the moment the timer fires still reports the track heard to its end: it was not left.
  const estall=ending();
  await estall.run('play()'); await drain(); await estall.answer('b'); await estall.answer('c');
  estall.run('startLatencies.push(400)');
  estall.run('var ta=X.audio; ta.currentTime=98.9; ta.listeners.timeupdate(); ta.currentTime=99.5; ta.listeners.waiting()'); estall.tick(700);
  assert.equal(estall.run('cur.videoId'),'b'); await drain();
  assert.equal(estall.events().filter(e=>e.kind==='end'&&e.videoId==='a').at(-1).played.at(-1)[1],100,'A stall does not make it a track left');
  // The next file let go meanwhile, an emergency pause, or a page not started: the timer does nothing.
  const egone=ending();
  await egone.run('play()'); await drain(); await egone.answer('b'); await egone.answer('c');
  egone.run('startLatencies.push(400)');
  egone.run("X.audio.currentTime=98.9; X.audio.listeners.timeupdate(); B.local.files.get('b').held=false; X.audio.currentTime=99.6"); egone.tick(700);
  assert.equal(egone.run('cur.videoId'),'a','A next file no longer held is not started early');
  const epause=ending();
  await epause.run('play()'); await drain(); await epause.answer('b'); await epause.answer('c');
  epause.run('startLatencies.push(400)');
  epause.run('var pa=X.audio; pa.currentTime=98.9; pa.listeners.timeupdate(); emergencyPaused=true; pa.currentTime=99.6'); epause.tick(700);
  assert.deepEqual(JSON.parse(epause.run('JSON.stringify([cur.videoId,maxPos<100,pa.endLead])')),['a',true,null],
    'An emergency pause leaves the timer nothing to do');
  epause.run('pa.listeners.timeupdate()');
  assert.equal(epause.run('pa.endLead'),null,'and no timer is set while it lasts');
  epause.run('emergencyPaused=false; started=false; pa.currentTime=99.2; pa.listeners.timeupdate()');
  assert.equal(epause.run('pa.endLead'),null,'nor while the page has not started');
  epause.run('started=true; pa.listeners.timeupdate(); started=false; pa.currentTime=99.6'); epause.tick(700);
  assert.equal(epause.run('cur.videoId'),'a','A timer that finds the page not started does nothing');
  // A next track that is not held does not start early: it would only begin loading.
  const enh=ending();
  await enh.run('play()'); await drain();
  enh.run('startLatencies.push(400)');
  enh.run('X.audio.currentTime=99.5; X.audio.listeners.timeupdate()'); enh.tick(2000);
  assert.equal(enh.run('cur.videoId'),'a','The next track is not held: no early start');
  // The lead is the median of the last five starts plus 50 ms, and never over a second.
  enh.run('startLatencies.splice(0,9,100,5000,300,200,4000)');
  assert.equal(enh.run('endLeadMs()'),350);
  enh.run('startLatencies.splice(0,9,3000)');
  assert.equal(enh.run('endLeadMs()'),1000);

  // (13) While a skip waits for the next track, the track left winds forward like a tape (#503): a wind of 500 ms
  // (speed and pitch up and back, at half the gain), then a held track left jumps ahead and plays 1.5 s as it is.
  const wf=ending();
  await wf.run('play()'); await drain(); await wf.answer('b'); await wf.answer('c'); await wf.answer('d');
  wf.run("command({cmd:'next'})"); await settle(); wf.tick(300);
  assert.equal(wf.run('cur.videoId'),'b');
  wf.run(`var lb=B.local.files.get('b'), nc=B.local.files.get('c'); nc.play=${silent}; lb.currentTime=20`);
  wf.run("command({cmd:'next'})"); await settle();
  assert.deepEqual(JSON.parse(wf.run('JSON.stringify([cur.videoId,handoff?.audio===lb,!!nc.paused,wind?.audio===lb])')),['c',true,false,true],
    'The next track starts at once, and the track left winds meanwhile');
  assert.equal(wf.run('lb.preservesPitch'),false,'Its pitch goes with its speed');
  wf.tick(250);
  assert.ok(Math.abs(wf.run('lb.playbackRate')-3.5)<0.2,'Mid-wind it runs at 3.5x: the next track is held, so the wind is at its fastest');
  assert.ok(Math.abs(wf.run('lb.volume/gainLinear()')-0.5)<0.05,'at half the gain');
  wf.run('applyGain(-6)');
  assert.ok(Math.abs(wf.run('lb.volume/gainLinear()')-0.5)<0.05,'A new gain keeps the wind lower');
  wf.tick(280);
  assert.deepEqual(JSON.parse(wf.run('JSON.stringify([lb.currentTime,lb.playbackRate,lb.volume===gainLinear()])')),[40,1,true],
    'After the wind it jumps a quarter of what is left ahead and plays as it is');
  wf.tick(1400);
  assert.equal(wf.run('lb.playbackRate'),1,'1.5 s as it is');
  wf.tick(400);
  assert.ok(wf.run('lb.playbackRate')>2,'Then the next wind');
  wf.run('nc.listeners.playing()');
  assert.deepEqual(JSON.parse(wf.run('JSON.stringify([lb.paused,lb.playbackRate,lb.preservesPitch,lb.volume===gainLinear(),wind,!!handoff])')),
    [true,1,true,true,null,false],'The next track sounds: the track left stops and is itself again');
  // A quick second tap takes the skip back: the track left is back at its own speed, pitch and gain.
  const wu=ending();
  await wu.run('play()'); await drain(); await wu.answer('b'); await wu.answer('c');
  wu.run(`var ua2=X.audio; B.local.files.get('b').play=${silent}`);
  wu.run("altx({cmd:'altx'})"); wu.tick(120);
  assert.ok(wu.run('ua2.playbackRate')>1,'It winds');
  wu.run('restoreAltx()'); await settle();
  assert.deepEqual(JSON.parse(wu.run('JSON.stringify([cur.videoId,ua2.paused,ua2.playbackRate,ua2.preservesPitch,ua2.volume===gainLinear(),wind])')),
    ['a',false,1,true,true,null],'An undo brings it back as it was');
  wu.tick(3000);
  assert.equal(wu.run('ua2.playbackRate'),1,'and no wind comes later');
  // A streamed track left winds but never jumps: a seek would ask the network the next track needs.
  const wst=ending();
  await wst.run('play()'); await drain(); await wst.answer('b'); await wst.answer('c');
  wst.run(`var sa3=X.audio; B.local.files.get('b').play=${silent}`);
  assert.equal(wst.run('!!sa3.held'),false);
  wst.run("altx({cmd:'altx'})"); wst.tick(2200);
  assert.deepEqual(JSON.parse(wst.run('JSON.stringify([handoff?.audio===sa3,sa3.currentTime])')),[true,0],'A streamed track left does not jump');
  // An emergency pause, or the track left running out, ends the wind at once.
  wst.run('emergencyPause()');
  assert.deepEqual(JSON.parse(wst.run('JSON.stringify([sa3.playbackRate,sa3.preservesPitch,wind])')),[1,true,null],'A pause puts it back at once');
  const wo=ending();
  await wo.run('play()'); await drain(); await wo.answer('b'); await wo.answer('c');
  wo.run(`var oa=X.audio; B.local.files.get('b').play=${silent}`);
  wo.run("altx({cmd:'altx'})"); wo.tick(250);
  wo.run('oa.paused=true; oa.listeners.pause()');
  assert.deepEqual(JSON.parse(wo.run('JSON.stringify([!!handoff,oa.playbackRate,oa.preservesPitch,wind])')),[false,1,true,null],'A track left that stops is itself again at once');
  // An end started early (#452) does not wind; a wind tells how far the next track has come; none near the end.
  const we=ending();
  await we.run('play()'); await drain(); await we.answer('b'); await we.answer('c');
  we.run(`startLatencies.push(400); var eb2=B.local.files.get('b'); eb2.play=${silent}; X.audio.currentTime=98.9; X.audio.listeners.timeupdate(); X.audio.currentTime=99.55`);
  we.tick(700);
  assert.deepEqual(JSON.parse(we.run('JSON.stringify([handoff?.kind,wind])')),['end',null],'An end does not wind');
  assert.ok(Math.abs(we.run('windShape(250,{duration:100,currentTime:10},0).rate')-1.6)<0.01,'Nothing of the next track yet: a slow, low wind');
  assert.ok(Math.abs(we.run('windShape(250,{duration:100,currentTime:10},0.5).rate')-2.55)<0.01,'half of it: faster');
  assert.equal(we.run('windShape(250,{duration:100,currentTime:98},1).rate'),1,'Within 3 s of its end it does not wind');
  assert.equal(we.run('nextComing(null)'),1,'A held next track has come');
  we.run('var nearEnd={held:true,duration:100,currentTime:88}; windJump(nearEnd); var farOff={held:true,duration:100,currentTime:10}; windJump(farOff)');
  assert.deepEqual(JSON.parse(we.run('JSON.stringify([nearEnd.currentTime,farOff.currentTime])')),[88,32.5],'A jump never lands in its last seconds');
  // #556: it lands on the track's signature moments ahead, then jumps evenly once none is left.
  we.run(`var song={moments:[12.5,61,96]}, m1={held:true,duration:100,currentTime:10}; windJump(m1,song);
    var m2={held:true,duration:100,currentTime:12}; windJump(m2,song); var m3={held:true,duration:100,currentTime:62}; windJump(m3,song);
    var m4={held:true,duration:100,currentTime:10}; windJump(m4,{moments:'x'})`);
  assert.deepEqual(JSON.parse(we.run('JSON.stringify([m1.currentTime,m2.currentTime,m3.currentTime,m4.currentTime])')),[12.5,61,71.5,32.5],
    'The next moment ahead; one less than 1 s ahead is passed; none left, or no moments: the even jump; never in the last seconds');
}
async function testSkipKeepsTheTrackUntilTheNextSounds(){
  function page(){
    const p=gestureHarness();
    p.run(`
      var timings=[], beacon=navigator.sendBeacon, nextAnswers=[];
      navigator.sendBeacon=(url,body)=>{ if(url==='/api/start-timing'&&JSON.parse(body).kind!=='frames') timings.push(JSON.parse(body)); return beacon(url,body) };
      var silentFile=id=>{ B.local.files.get(id).play=function(){ this.paused=false; return Promise.resolve() } };
    `);
    p.kinds=()=>p.events().map(e=>e.kind+':'+e.videoId);
    p.text=id=>p.dom.get(id).textContent;
    p.last=()=>JSON.parse(p.run('JSON.stringify(timings.at(-1)??null)'));
    p.asked=()=>p.run("calls.filter(c=>c.url.startsWith('/api/next')).length");
    // Nothing is prepared, and the worker leaves /api/next unanswered until answer().
    p.silentWorker=()=>p.run(`q=[]; exploration=null;
      api=(url,body)=>{ calls.push({url,body}); return url.startsWith('/api/next')?new Promise(resolve=>nextAnswers.push(resolve)):Promise.resolve({}) };`);
    p.answer=async ids=>{ p.run(`nextAnswers.shift()(${JSON.stringify(ids)}.map(id=>({...tracks.find(t=>t.videoId===id)})))`); for(let i=0;i<3;i++) await settle() };
    // The track left runs out. A browser fires 'pause' and then 'ended' when an element reaches its end.
    p.runOut=async name=>{
      p.run(`${name}.currentTime=${name}.duration; ${name}.paused=true; ${name}.listeners.pause(); ${name}.listeners.ended()`);
      await settle(); await p.run('eventDelivery');
    };
    return p;
  }
  const pick=(record,keys)=>Object.fromEntries(keys.map(k=>[k,record?.[k]]));

  // (1) Nothing to switch to: the track plays on and stays on show, the skip is reported, and the worker is asked.
  const p=page(); await p.start(); p.silentWorker();
  p.run("var left=X.audio; command({cmd:'next'})"); await settle();
  assert.equal(p.run('left.paused'),false,'A skip with nothing to switch to leaves the track playing');
  assert.equal(p.text('title'),'Song a','and on show');
  assert.equal(p.text('status'),'Следующий трек ещё не готов');
  assert.equal(p.dom.get('player-shell').dataset.playing,'true');
  p.run('fit()'); assert.equal(p.text('buffer'),'Выбираю следующий трек…');
  assert.deepEqual(p.kinds(),['early:a'],'The skip is reported at once');
  assert.deepEqual([p.events()[0].pos,p.events()[0].dwell],[20,3],'with what was heard up to the skip');
  assert.equal(p.asked(),1,'and the page asks the worker');
  const heard=p.run('listenedSeconds()');
  p.tick(60000); p.run('left.currentTime=80; left.listeners.timeupdate()'); await settle();
  assert.equal(p.run('left.paused'),false,'A long wait is not silence');
  assert.deepEqual([p.text('title'),p.text('status'),p.text('elapsed')],['Song a','Следующий трек ещё не готов','1:20'],
    'The window keeps the track that is heard, and follows its position');
  assert.equal(p.run('listenedSeconds()'),heard,'What it plays after the skip is not counted as listening');
  p.run("like(); command({cmd:'next'}); altx()"); p.tick(300); await settle();
  assert.deepEqual(p.kinds(),['early:a'],'Like rates nothing, and more skips before a track is named add nothing');
  assert.equal(p.asked(),1,'nor ask again');
  assert.equal(p.run('LIVE.handover()'),null,'The page code is not replaced while the track left plays on');
  await p.answer(['b']);
  assert.equal(p.run('cur.videoId'),'b');
  assert.equal(p.run('X.audio.paused'),false);
  assert.equal(p.run('left.paused'),true,'The track left stops when the next one sounds');
  assert.deepEqual([p.text('title'),p.text('status')],['Song b','']);
  await p.run('eventDelivery');
  assert.deepEqual(p.kinds(),['early:a','start:b']);
  assert.deepEqual(pick(p.last(),['cause','ended','v','silence_ms','worker_ms']),{cause:'early',ended:'playing',v:'b',silence_ms:0,worker_ms:0},
    'The listener heard no silence, and the record says so (issue #287)');
  assert.notEqual(p.run('LIVE.handover()'),null);

  // (2) The next track is named and its audio has not started: the track left plays until it does, then stops in the
  // same moment.
  const named=page(); await named.start();
  named.run("var left=X.audio; silentFile('b'); command({cmd:'next'})"); await settle();
  assert.equal(named.run('cur.videoId'),'b','The next track is named at once');
  assert.equal(named.run('left.paused'),false,'The track left plays until the next one sounds');
  assert.equal(named.text('title'),'Song a','and stays on show');
  named.tick(1600);
  assert.equal(named.text('status'),'Следующий трек ещё не готов');
  named.run('fit()');
  assert.deepEqual([named.text('buffer'),named.run("shownQueue().map(t=>t.videoId).join()")],['В очереди: 3','b,c,d'],
    'The named track is shown as the next one');
  named.run('left.currentTime=95');
  assert.deepEqual(JSON.parse(named.run("var screens=BLOCK_HOSTS['track-screens'](); "+
    "JSON.stringify([screens.cur()?.videoId,screens.position(),screens.next()?.videoId])")),['a',95,'b'],
    'The media screens follow the track on show: its position, and the named track as the next one (#281)');
  named.run("var b=B.local.files.get('b'), playing=b.listeners.playing, leftAtSound;"+
    "b.listeners.playing=()=>{ leftAtSound=left.paused; playing() }; b.listeners.playing()");
  assert.deepEqual([named.run('leftAtSound'),named.run('left.paused')],[false,true],'It stops the moment the next track sounds');
  assert.deepEqual([named.text('title'),named.text('status')],['Song b','']);
  await named.run('eventDelivery');
  assert.deepEqual(named.kinds(),['early:a','start:b'],'One skip, one start');

  // (2b) More skips while the named track has not sounded do not drop it: that track, shown as the next one, is not
  // left unheard (H1), and the track left plays on. A quick double tap of right Ctrl keeps nothing and brings nothing
  // back.
  const again=page(); await again.start();
  again.run("var left=X.audio; silentFile('b'); command({cmd:'next'})"); await settle();
  again.run("command({cmd:'next'}); nextTrack('early')"); await settle();
  again.run('altx()'); again.tick(100); again.run('altx()'); again.tick(300); await settle();
  assert.deepEqual([again.run('cur.videoId'),again.run('left.paused'),again.text('title')],['b',false,'Song a'],
    'A second skip keeps the named track as the next one, and the track left playing');
  assert.equal(again.run('altxGesture'),null);
  assert.notEqual(again.text('status'),'Прошлый трек возвращён · на 30% остатка вперёд');
  assert.equal(again.run("B.local.files.get('b').currentTime"),0,'and the named track does not jump ahead');
  again.run("var b=B.local.files.get('b'); b.paused=false; b.listeners.playing()"); await settle();
  await again.run('eventDelivery');
  assert.deepEqual([again.run('cur.videoId'),again.run('left.paused'),again.text('title')],['b',true,'Song b']);
  assert.deepEqual(again.kinds(),['early:a','start:b'],'Only the first skip is reported, and the named track plays');
  again.tick(1000); await settle(); await again.run('eventDelivery');
  assert.deepEqual([again.run('cur.videoId'),again.kinds()],['b',['early:a','start:b']],'The double tap kept no skip');

  // (2c) A press while the named track has not sounded is not lost (#479): once that track sounds, the press skips it.
  // Two presses 0.8 s apart that reach the page together, the earlier one second, are two skips (#445).
  const later=page(); await later.start();
  later.run("var left=X.audio; silentFile('b'); var at=Date.now(); altx({at:at+800,got:at+900}); altx({at,got:at+900})");
  await settle();
  assert.deepEqual([later.run('cur.videoId'),later.run('left.paused'),later.run('laterSkips.length')],['b',false,1],
    'The second press waits for the named track, and the track left plays on');
  assert.deepEqual(later.run("JSON.stringify(timings.filter(t=>t.kind==='key').map(t=>t.did))"),'["skip","later"]',
    'and the worker log says so');
  later.tick(300); await settle();
  assert.equal(later.run('cur.videoId'),'b','A kept press does nothing before the named track sounds');
  later.run("var b=B.local.files.get('b'); b.paused=false; b.listeners.playing()"); await settle();
  assert.equal(later.text('title'),'Song b','The named track sounds and comes on show');
  later.tick(1); await settle(); later.tick(300); await settle(); await later.run('eventDelivery');
  assert.deepEqual([later.run('cur.videoId'),later.run('laterSkips.length')],['c',0],'then the kept press skips it');
  assert.deepEqual(later.kinds().slice(0,3),['early:a','start:b','early:b'],'The named track was heard, then left');
  assert.deepEqual(later.run("JSON.stringify(timings.filter(t=>t.kind==='key').map(t=>t.did))"),'["skip","later","skip"]');
  // A press kept longer than LATER_SKIP_MS is dropped, and a pause drops the kept presses.
  const stale=page(); await stale.start();
  stale.run("var left=X.audio; silentFile('b'); var at=Date.now(); altx({at,got:at}); altx({at:at+800,got:at+800})"); await settle();
  stale.tick(31000); stale.run("var b=B.local.files.get('b'); b.paused=false; b.listeners.playing()"); await settle();
  stale.tick(1); await settle();
  assert.deepEqual([stale.run('cur.videoId'),stale.run('laterSkips.length')],['b',0],'A press kept for over 30 s is dropped');
  // A quick second tap takes a kept press back, by the press times: with neither track held, two presses 0.8 s apart
  // and a third 0.1 s after the second skip the named track once, and the next track plays on.
  const taken=page(); await taken.start();
  taken.run("var left=X.audio; silentFile('b'); silentFile('c'); var at=Date.now(); altx({at,got:at}); "+
    "altx({at:at+800,got:at+800}); altx({at:at+900,got:at+900})"); await settle();
  assert.equal(taken.run('laterSkips.length'),0,'The quick second tap takes the kept press back');
  assert.deepEqual(taken.run("JSON.stringify(timings.filter(t=>t.kind==='key').map(t=>t.did))"),'["skip","later","restore"]');
  taken.run("var b=B.local.files.get('b'); b.paused=false; b.listeners.playing()"); await settle();
  taken.tick(1); await settle(); taken.tick(300); await settle();
  assert.equal(taken.run('cur.videoId'),'b','and the named track plays on');
  // Two kept presses 0.8 s apart that reach the page together are two presses (#445), not a press and its take-back.
  const both=page(); await both.start();
  both.run("var left=X.audio; silentFile('b'); silentFile('c'); var at=Date.now(); altx({at,got:at+1700}); "+
    "altx({at:at+800,got:at+1700}); altx({at:at+1600,got:at+1700})"); await settle();
  assert.deepEqual([both.run('laterSkips.length'),both.run("JSON.stringify(timings.filter(t=>t.kind==='key').map(t=>t.did))")],
    [2,'["skip","later","later"]'],'Two kept presses 0.8 s apart stay two');
  // A page swapped in place keeps a kept press. Today a swap waits while the skip's transition is open, which lasts
  // until the named track sounds; the hand-over keeps the press should that wait ever end sooner.
  const swapped=page(); await swapped.start();
  swapped.run("var left=X.audio; silentFile('b'); var at=Date.now(); altx({at,got:at}); altx({at:at+800,got:at+800})"); await settle();
  await swapped.runOut('left');
  assert.deepEqual([swapped.run('!!handoff'),swapped.run('laterSkips.length')],[false,1]);
  assert.equal(swapped.run('LIVE.handover()'),null,'The swap waits for the open transition');
  swapped.run('cancelAltxTransition(); var handed=LIVE.handover(); poll=async()=>{}; laterSkips.length=0; liveAdopt(handed)');
  assert.equal(swapped.run('laterSkips.length'),1,'A swapped page keeps the kept press');
  const stopped=page(); await stopped.start();
  stopped.run("silentFile('b'); var at=Date.now(); altx({at,got:at}); altx({at:at+800,got:at+800})"); await settle();
  assert.equal(stopped.run('laterSkips.length'),1);
  stopped.run('emergencyPause()'); await settle();
  assert.equal(stopped.run('laterSkips.length'),0,'A pause drops the kept presses');

  // (3) The give-up of issue #98 applies to the named track while the track left plays on.
  const stuck=page(); await stuck.start();
  stuck.run("var left=X.audio; silentFile('b'); B.local.files.get('c').readyState=4; command({cmd:'next'})"); await settle();
  stuck.tick(7900); await settle();
  assert.deepEqual([stuck.run('cur.videoId'),stuck.run('left.paused')],['b',false],'The track left plays while the named one stays silent');
  stuck.tick(100); await settle(); await stuck.run('eventDelivery');
  assert.equal(stuck.run('cur.videoId'),'c','After 8 s a buffered track plays');
  assert.equal(stuck.run('left.paused'),true,'and the track left stops then');
  assert.deepEqual(stuck.kinds(),['early:a','stalled:b','start:c']);

  // (4) A prepared option switches at once, as before.
  const option=page(); await option.start();
  option.run("q=[]; exploration=[{...tracks[2],queue_id:-3}]; primeQueue(); var left=X.audio; command({cmd:'next'})"); await settle();
  assert.deepEqual([option.run('cur.videoId'),option.run('X.audio.paused'),option.run('left.paused')],['c',false,true]);
  assert.equal(option.text('title'),'Song c');

  // (5) Right Ctrl with nothing prepared: the skip commits after 200 ms, and the next track starts when it comes. The
  // plot dims only while the gesture is pending, and the next track slides in when it sounds.
  const right=page(); await right.start(); right.silentWorker();
  right.run(`var effects=[]; $('queue-plot').animate=(frames,options)=>{
    const effect={frames,options,cancelled:false,cancel(){ this.cancelled=true }}; effects.push(effect); return effect };`);
  right.run('var left=X.audio; altx()'); right.tick(100);
  assert.deepEqual([right.run('effects.length'),right.run('effects[0].options.fill'),right.run('effects[0].cancelled')],[1,'forwards',false],
    'The plot dims while the gesture is pending');
  right.tick(100); await settle();
  assert.equal(right.run('left.paused'),false);
  assert.equal(right.run('effects[0].cancelled'),true,'and no longer once the skip commits, while the track left plays on');
  assert.deepEqual(right.kinds(),['early:a']);
  assert.equal(right.events()[0].manual_switch,true);
  await right.answer(['b']); await right.run('eventDelivery'); right.run('fit()');
  assert.deepEqual([right.run('cur.videoId'),right.run('left.paused')],['b',true]);
  assert.deepEqual([right.run('effects.length'),right.run('effects[1].frames[0].translate')],[2,'-12px 0'],'The next track slides in when it sounds');
  assert.deepEqual(pick(right.last(),['cause','silence_ms']),{cause:'alt_x',silence_ms:0});

  // (6) A second tap within 200 ms takes the skip back: the track never stopped, so it goes on where it is.
  const undo=page(); await undo.start(); undo.silentWorker();
  undo.run('var left=X.audio; altx()'); undo.tick(100);
  assert.equal(undo.run('left.paused'),false);
  undo.run('altx()'); undo.tick(300); await settle();
  assert.equal(undo.run('cur.videoId'),'a');
  assert.equal(undo.run('X.audio===left&&!left.paused'),true,'Taking the skip back leaves the track playing');
  assert.equal(undo.run('X.pos()'),20,'where it is: nothing jumps');
  assert.equal(undo.run('halfskip'),false,'and nothing was skipped over');
  assert.deepEqual([undo.text('title'),undo.text('status'),undo.run('trackWait')],['Song a','',null]);
  assert.equal(undo.events().length,0,'Nothing is reported');
  undo.tick(1000); undo.run('left.currentTime=21; left.listeners.timeupdate()');
  assert.equal(undo.run('listenedSeconds()'),4,'and its listening clock runs again');

  // (7) The track left runs out before the next one comes: the silence begins there, and the window shows the wait,
  // counted from then: the minute the track played on was not waiting.
  const out=page(); await out.start(); out.silentWorker();
  out.run("var left=X.audio; command({cmd:'next'})"); await settle();
  out.tick(60000);
  await out.runOut('left');
  assert.deepEqual([out.text('title'),out.text('status'),out.dom.get('player-shell').dataset.playing],
    ['Выбираю следующий трек…','Жду трек…','false'],'When the track left runs out the window shows the wait at once');
  assert.deepEqual(out.kinds(),['early:a'],'Its end is not reported: the skip was');
  assert.equal(out.asked(),1,'and the page does not move on a second time');
  out.tick(11000);
  assert.equal(out.text('status'),'Жду трек · 11 с','The wait on show counts the silence');
  await out.answer(['b']);
  assert.deepEqual([out.run('cur.videoId'),out.run('X.audio.paused')],['b',false]);
  assert.deepEqual(pick(out.last(),['cause','ended','v','silence_ms','worker_ms','next_ms']),
    {cause:'early',ended:'playing',v:'b',silence_ms:11000,worker_ms:11000,next_ms:11000},'The silence counts from the end of the track left');
  await out.run('eventDelivery');
  assert.deepEqual(out.kinds(),['early:a','start:b']);
  // (7b) Something outside the player pauses the track left and plays it again before a track is named: that is not a
  // start of its own, and the window keeps the wait.
  const resumed=page(); await resumed.start(); resumed.silentWorker();
  resumed.run("var left=X.audio; command({cmd:'next'})"); await settle();
  resumed.run('left.paused=true; left.listeners.pause()'); await settle();
  resumed.run('left.paused=false; left.listeners.playing(); left.currentTime=50; left.listeners.timeupdate()'); await settle();
  await resumed.run('eventDelivery');
  assert.deepEqual(resumed.kinds(),['early:a'],'The skipped track playing again from outside is not reported a second time');
  assert.deepEqual([resumed.text('title'),resumed.run('started'),resumed.run('listenedSeconds()')],['Выбираю следующий трек…',false,3]);
  await resumed.answer(['b']); await resumed.run('eventDelivery');
  assert.deepEqual([resumed.run('cur.videoId'),resumed.kinds()],['b',['early:a','start:b']]);

  // (8) A pause while a named track has not sounded stops both; the window shows that track, and Resume plays it.
  const paused=page(); await paused.start();
  paused.run("var left=X.audio; silentFile('b'); command({cmd:'next'})"); await settle(); paused.tick(2000);
  paused.run('emergencyPause()');
  assert.deepEqual([paused.run('left.paused'),paused.run('X.audio.paused'),paused.text('title')],[true,true,'Song b'],
    'A pause stops the track left too, which leaves the window');
  paused.run("delete B.local.files.get('b').play; resumePlayback()"); await settle();
  assert.deepEqual([paused.run('cur.videoId'),paused.run('X.audio.paused'),paused.run('left.paused')],['b',false,true],
    'Resume plays the named track, not the track left');
  // With no track named the pause takes the wait over as before (issue #143).
  const waiting=page(); await waiting.start(); waiting.silentWorker();
  waiting.run("var left=X.audio; command({cmd:'next'})"); await settle(); waiting.tick(2000);
  waiting.run('emergencyPause()');
  assert.deepEqual([waiting.run('left.paused'),waiting.text('title')],[true,'Выбираю следующий трек…']);
  waiting.run('resumePlayback()'); await settle();
  assert.equal(waiting.run('left.paused'),true,'Resume does not play the track left again');
  await waiting.answer(['b']);
  assert.deepEqual([waiting.run('cur.videoId'),waiting.run('X.audio.paused')],['b',false]);

  // (9) The next track is the same recording as the track left: its own file starts again from the top.
  const replay=page(); await replay.start();
  replay.run("q=[{...tracks[0],queue_id:'q-a-again'}]; var left=X.audio; command({cmd:'next'})"); await settle();
  assert.deepEqual([replay.run('cur.queue_id'),replay.run('X.audio===left&&!left.paused'),replay.run('X.pos()')],['q-a-again',true,0]);

  // (10) The named track cannot be played, and nothing else is prepared: the track left plays on, and when it runs out
  // the window shows the wait, not the failed track.
  for(const [setup,fail,kind] of [["q=[tracks[1]]; silentFile('b')","B.local.files.get('b').listeners.error()",'Local file'],
    ["q=[{...tracks[1],audio_url:undefined}]; B.local.files.delete('b')",'','File is not ready']]){
    const broken=page(); await broken.start(); broken.silentWorker();
    broken.run(setup+"; var left=X.audio; command({cmd:'next'})"); await settle();
    broken.run(fail); await settle();
    assert.deepEqual([broken.run('left.paused'),broken.text('title'),broken.text('status')],[false,'Song a','Следующий трек ещё не готов'],
      'A next track that cannot be played leaves the track left playing: '+kind);
    assert.deepEqual(broken.kinds(),['early:a','unplayable:'+kind+':b']);
    await broken.runOut('left');
    assert.equal(broken.text('title'),'Выбираю следующий трек…');
    assert.deepEqual(broken.kinds(),['early:a','unplayable:'+kind+':b'],'and its end is not reported');
  }

  // (11) Closing the window while the track left plays does not report the skip a second time.
  const closing=page(); await closing.start(); closing.silentWorker();
  closing.run("command({cmd:'next'})"); await settle();
  closing.fire('pagehide');
  assert.equal(closing.beacons().length,0);

  // (12) Something outside the player pauses the track left (the browser or the system): the silence begins there, as
  // when it runs out, the window shows the named track, and the page code may be replaced again.
  const outside=page(); await outside.start();
  outside.run("var left=X.audio; silentFile('b'); command({cmd:'next'})"); await settle(); outside.tick(500);
  outside.run('left.paused=true; left.listeners.pause()');
  assert.deepEqual([outside.run('handoff'),outside.text('title'),outside.text('status'),outside.dom.get('player-shell').dataset.playing],
    [null,'Song b','Жду звук…','false'],'A pause from outside the player ends the handoff');
  outside.tick(1000);
  outside.run("var b=B.local.files.get('b'); b.paused=false; b.listeners.playing()"); await settle();
  assert.deepEqual([outside.run('cur.videoId'),outside.text('title'),outside.text('status')],['b','Song b','']);
  assert.deepEqual(pick(outside.last(),['cause','ended','v','silence_ms']),{cause:'early',ended:'playing',v:'b',silence_ms:1000});
  assert.notEqual(outside.run('LIVE.handover()'),null);
}

Promise.resolve(vm.runInContext('eventDelivery',context)).then(()=>{
vm.runInContext(`
  var releaseRefill, refillCalls=0;
  showQueue=()=>{};
  api=()=>{refillCalls++; return new Promise(resolve=>{releaseRefill=resolve})};
  q=[]; cur={queue_id:'old-current',videoId:'sc:old-current'}; picked=new Set(['heard']);
  var pendingRefill=savedRefill();
  var joinedRefill=savedRefill();
  q=[{queue_id:'queued',videoId:'sc:queued'}]; cur={queue_id:'new-current',videoId:'sc:new-current'};
  picked.add(queueKey(cur));
  releaseRefill([{queue_id:'queued',videoId:'sc:queued'},{queue_id:'new-current',videoId:'sc:new-current'},
                 {queue_id:'heard',videoId:'sc:heard'},{queue_id:'next',videoId:'sc:next'},{queue_id:'next',videoId:'sc:next'}]);
`,context);
return vm.runInContext('pendingRefill',context);
}).then(async ()=>{
  assert.equal(vm.runInContext('pendingRefill===joinedRefill',context),true);
  assert.equal(vm.runInContext('refillCalls',context),1,'Concurrent refills share one server request');
  await testQueueHttpFailurePreservesReadyPlayback();
  await testPlayedRangesBelongToOneOccurrence();
  await testSkipBeforeSoundReportsNavigationEvidence();
  await testEmergencyPause();
  await testPollSaysWhetherMusicSounds();
  await testFailedBlockLoadsAgain();
  await testPageReportsPauseAndBuffer();
  await testStartsPausedOnlyWhenTold();
  await testWaitingForATrack();
  await testQueueLineFollowsPlayback();
  await testVolumeBeforeFirstState();
  await testVolumeStateApplied();
  await testVolumeReportCadence();
  await testVolumeMomentNamesTheSoundingTrack();
  await testVolumeLeavingOnHandover();
  await testVolumeSwapKeepsWhatSounds();
  await testV2HandoverServesAnOlderPage();
  await testV2AdoptsV1Handover();
  await testVolumeCompatMode();
  await testVolumeGuestAndPreview();
  await testNoVolumeWritesFromThePage();
  await testVolumeScaleFromState();
  await testVolumeStripLeftToTheExe();
  await testVolupWhileLedIsIgnored();
  await testVolumeStoreWrittenOnlyByTheLeader();
  await testVolumeLateStateForARetiredGeneration();
  await testVolumeInvalidStateParks();
  await testVolumeOwnerRestartReports();
  await testJevUsageRefresh();
  await testFfmpegRow();
  await testNoWindowClickForWhatTheTrayDoes();
  await testAltXChartTransition();
  await testListSlideRunsVertically();
  await testTrackCardShape();
  await testTimelineZoom();
  await testTrackPageFlip();
  await testSkipBurstReadyReserve();
  await testOptimisticGestures();
  await testPlayOnOpen();
  await testStaleYieldAndResume();
  await testAudibleReaction();
  await testSkipIsMeasuredUpToTheKeyPress();
  await testNextPickProbesBySound();
  await testGuestPlayback();
  await testCommittedFIFO();
  await testDiagnosticsRequests();
  await testOldDevUiIsGone();
  await testAlgorithmPanel();
  await testBetContributionsWorkedOutOnce();
  await testAlgorithmPanelStatsCadence();
  await testReplacedPageKeepsWhatTheWindowShowed();
  await testReplacedPageStartsMusicWhenNothingPlays();
  await testReplacedPageKeepsItsOwnDiagnosticsLimits();
  await testManualSwitchFlags();
  await testOrderedEventDelivery();
  await testFailedPreloadRecovery();
  testPlatformPresentation();
  await testPriorityChartAndStartPolicy();
  await testColoredTrackList();
  await testTrustScaleAndImmediatePreparedResponse();
  await testUncommittedExplorationAndMillisecondListening();
  await testDurationTimelineAndNaturalHandoff();
  await testBarsShowTheChanceToKeepATrack();
  await testTimelineTopIsTheSessionRecord();
  await testTimelineRecordOutlivesThePage();
  await testBetGraphRescalesOnQueueGrowth();
  await testBetGraphWithAnEmptyQueue();
  await testBlocksReadThePageThroughTheirHost();
  await testTrackCardBackgroundFollowsTheTrack();
  await testTrackCardMediaScreens();
  await testNextTrackVideosWaitReady();
  await testBrokenBlockKeepsTheMusic();
  await testReplacedGenerationDrawsNowhere();
  await testShortSuccessorStartsAtFullWidth();
  await testShortSuccessorStartsAtFullWidth(12,100);
  await testCurrentInfoStaysInsideItsBetColumn();
  await testOneBlocksCheckAtATime();
  await testWindowReadsTakeTurns();
  await testReplacedPageLogsFirstSoundOnce();
  await testSilenceBeforeEveryStart();
  await testStallAfterStartIsRecorded();
  await testSkipKeyJudgedByPressTimes();
  await testSkipThroughTheExeWindow();
  await testChangeOfTrackSendsItsFrames();
  await testChangeFramesNameLongFramesAndLoads();
  await testSkimWhileTheSkipKeyIsHeld();
  await testSkipOnKeyDown();
  await testQuickSkipUsesTheAnswerOnItsWay();
  await testGiveUpOnAudioThatNeverStarts();
  await testSkipKeepsTheTrackUntilTheNextSounds();
  await testTracksPlayFromMemory();
  await testNextCarriesWhatPlayed();
  await testSkipBurstTakesASpare();
  await testNextNamesTheSparesHeld();
  await testVolumeMomentFollowsTheSkippedTrackThatPlaysOn();
  assert.equal(vm.runInContext('JSON.stringify(q.map(t=>t.videoId))',context),JSON.stringify(['sc:queued','sc:next']));
  vm.runInContext(`
    var libraryId=0;
    play=savedPlay; refill=savedRefill;
    api=async ()=>[{videoId:'sc:library',title:'Saved song',artists:'Artist',from_library:true,
      queue_id:'library-'+(++libraryId),audio_url:'/api/audio?v=sc:library'}];
    q=[]; cur=null; picked=new Set();
  `,context);
  await vm.runInContext('play()',context);
  vm.runInContext('B.local.load(cur); B.local.seek(100)',context);
  const firstToken=vm.runInContext('cur.queue_id',context);
  await vm.runInContext('refill()',context);
  assert.equal(vm.runInContext('q.length',context),1,'A committed library replay has its own queue identity');
  await vm.runInContext("nextTrack('end')",context);
  assert.equal(vm.runInContext('cur.videoId',context),'sc:library');
  assert.notEqual(vm.runInContext('cur.queue_id',context),firstToken);
  assert.equal(vm.runInContext('picked.size',context),2,'Each intentional replay has its own identity');
  const audioCount=created.length;
  vm.runInContext('B.local.load(cur)',context);
  assert.equal(created.length,audioCount,'Replay reuses the complete local file');
  assert.equal(vm.runInContext('B.local.pos()',context),0);
  assert.equal(element('status').textContent,'Играет из твоей библиотеки · Новые треки скачиваются');

  vm.runInContext(`
    picked.add('heard'); q=[];
    api=async ()=>[
      {videoId:'sc:library',from_library:true,queue_id:cur.queue_id},
      {videoId:'sc:heard',queue_id:'heard'},
      {videoId:'sc:new',queue_id:'new',title:'Next'}, {videoId:'sc:new',queue_id:'new',title:'Duplicate'}
    ];
  `,context);
  await vm.runInContext('refill()',context);
  assert.equal(vm.runInContext('JSON.stringify(q.map(t=>t.videoId))',context),JSON.stringify(['sc:new']));

  vm.runInContext(`
    showQueue=savedShowQueue;
    q=Array.from({length:5},(_,i)=>({videoId:'q'+i,title:'Ready '+i,artists:'Artist'}));
    W={sources:[{title:'Playlist & Radio'}]};
    S={counts:{pool:782,liked:2,disliked:13},candidates:614,ready:5,prepared:6,library:1,selection_trust:82,
      selection_metrics:{catalog_size:782,listened_percent:62.5,bet_accuracy_percent:71.8,bet_count:8},
      downloading:2,download_progress:[{videoId:'loading',title:'New & warm',percent:42.6}],
      sources:[{source:'SoundCloud related',found:20,passed:10,ready:5,liked:1,skipped:2}]};
    showQueue();
  `,context);
  assert.equal(element('bet-bars').children.length,6);
  assert(element('bet-bars').textContent.includes('Ready 4'));
  assert(element('buffer').textContent.includes('5'));
  assert.equal(element('trust-metrics').textContent,'База 782 · Прослушано в среднем 63% · Точность ставок 72% (8)');
  assert(element('loading').innerHTML.includes('New &amp; warm · 43%'));
  assert(element('loading').innerHTML.includes('Downloading 2'));
  assert(element('sources').innerHTML.includes('кандидатов 614'));
  assert(element('sources').innerHTML.includes('новых 5'));
  assert(element('sources').innerHTML.includes('<th>файлы</th>'));
  assert(!element('sources').innerHTML.includes('готово к игре'));
  assert(element('why').innerHTML.includes('Playlist &amp; Radio'));

  vm.runInContext('q=[]; api=async()=>[]',context);
  await vm.runInContext('play()',context);
  assert.equal(vm.runInContext('cur',context),undefined);
  assert.equal(element('title').textContent,'Нет готового трека');
  assert.equal(element('artist').textContent,'');
  assert.equal(element('pick').textContent,'');
  assert.equal(element('why').textContent,'—');
  const appName=vm.runInContext('APP_NAME',context);
  assert.equal(context.document.title,appName);
  assert(html.includes(`<title>${appName}</title>`));
  assert(!html.includes('готовлю полностью загруженные треки'));
  // M39: actual selection evidence stays distinct from track labels and current mood.
  vm.runInContext(`
    var labAudio={currentTime:12,paused:false}, labCalls=calls.length;
    X={audio:labAudio,play(){throw Error('Lab must not play')},pause(){throw Error('Lab must not pause')}};
    cur={videoId:'fixture',title:'<track>',artists:'Artist',bet_score:.2,
      bet_mood:'energy_high',bet_contributions:{experience:.08,game:-.04,jev:.12,session_mood:0}};
    renderSelectionLab();
  `,context);
  assert(element('selection-work').innerHTML.includes('&lt;track&gt;'));
  assert(!element('selection-work').innerHTML.includes('<track>'));
  assert(element('selection-work').innerHTML.includes('Long-term listening'));
  assert(element('selection-work').innerHTML.includes('+6.0'));
  assert(element('selection-work').innerHTML.includes('-2.0'));
  assert(element('selection-work').innerHTML.includes('0.0'));
  assert(element('selection-work').innerHTML.includes('energy high'));
  assert(!element('selection-work').innerHTML.includes('not saved'),'What does not work yet is not shown');
  assert.equal(vm.runInContext('X.audio===labAudio && labAudio.currentTime===12 && !labAudio.paused && calls.length===labCalls',context),true);
  vm.runInContext('cur={title:"Unscored",bet_contributions:{jev:NaN,game:Infinity}}; renderSelectionLab()',context);
  assert(element('selection-work').innerHTML.includes('Not recorded'));
  assert(!element('selection-work').innerHTML.includes('NaN'));
  assert(!element('selection-work').innerHTML.includes('Infinity'));
  assert(!element('selection-work').innerHTML.includes('energy high'));
  vm.runInContext("location.search='?guest'; renderSelectionLab()",context);
  assert.equal(element('selection-lab').hidden,true);
  vm.runInContext("location.search='?preview'",context);
  vm.runInContext('cur=null; renderSelectionLab()',context);
  assert.equal(element('selection-work').textContent,'Жду трек.');
  vm.runInContext(`
    var resourceAudio=X.audio, resourceCalls=calls.length;
    renderResources({cpu_percent:12.5,cpu_peak:25,ram_mib:80,
      manual_switches_per_minute:4,local_fingerprints:96});
  `,context);
  assert.equal(element('player-resources').hidden,false);
  assert(element('player-resources').textContent.includes('12,5%'));
  assert(element('player-resources').textContent.includes('25%'));
  assert(element('player-resources').textContent.includes('80'));
  assert(!element('player-resources').textContent.includes('96'),'Fingerprints are off in the exe: not shown');
  assert.equal(vm.runInContext('X.audio===resourceAudio && calls.length===resourceCalls',context),true);
  vm.runInContext('renderResources(null)',context);
  assert.equal(element('player-resources').hidden,true);
  // The owner 2026-12-08: to the playlist when full-height and narrower than the screen; to the timeline when wider than
  // tall; any other size keeps the mode.
  const layoutFor=(w,h)=>vm.runInContext(`(()=>{ const d=document.documentElement, keep=[d.clientWidth,d.clientHeight,window.screen];
    window.screen={availWidth:1920,availHeight:1040}; d.clientWidth=${w}; d.clientHeight=${h};
    const r=listLayout(); [d.clientWidth,d.clientHeight,window.screen]=keep; return r })()`,context);
  assert.equal(layoutFor(1920,1012),false,'maximized / full screen: timeline');
  assert.equal(layoutFor(500,600),false,'taller than wide but not full height: keeps the timeline');
  assert.equal(layoutFor(400,1012),true,'docked full-height column: playlist');
  assert.equal(layoutFor(500,600),true,'taller than wide but not full height: keeps the playlist');
  assert.equal(layoutFor(800,700),false,'wider than tall: timeline');
  assert.equal(layoutFor(1920,300),false,'full-width strip: timeline');
  // Issue #564: the tray's «Вид окна» fixes a view at any size, and «Сам» gives the shape its say back. The choice
  // arrives as a window message from the exe, and is kept where a page swapped in place reads it.
  const choose=mode=>vm.runInContext(`windowCommand({data:{via:'window',cmd:'display',mode:'${mode}'}})`,context);
  choose('playlist');
  assert.equal(vm.runInContext('displayMode',context),'playlist');
  assert.equal(vm.runInContext("$('player-shell').dataset.layout",context),'list','the window is redrawn at once');
  assert.equal(vm.runInContext('globalThis.ADHD_DISPLAY_MODE',context),'playlist','kept for a page swapped in place');
  assert.equal(layoutFor(1920,1012),true,'playlist chosen: a maximized window shows the playlist');
  assert.equal(layoutFor(800,700),true);
  choose('timeline');
  assert.equal(vm.runInContext("$('player-shell').dataset.layout",context),undefined,'and back to the timeline at once');
  assert.equal(layoutFor(400,1012),false,'timeline chosen: a docked column shows the timeline');
  choose('nonsense');
  assert.equal(vm.runInContext('displayMode',context),'timeline','an unknown mode changes nothing');
  vm.runInContext(`windowCommand({data:{cmd:'display',mode:'playlist'}})`,context);
  assert.equal(vm.runInContext('displayMode',context),'timeline','only the exe window sends it');
  choose('auto');
  assert.equal(layoutFor(400,1012),true,'automatic again: the docked column is the playlist');
  assert.equal(layoutFor(800,700),false,'and a wide window the timeline');
  vm.runInContext('listMode=false',context);
  // The current card in the playlist slides out with the time left (X.pos()=20 of 100 s here).
  vm.runInContext("cur={queue_id:'slide-queue',videoId:'x',title:'t',artists:'a'}; X={pos:()=>20,dur:()=>100,seek(){},play(){},pause(){}}",context);
  assert.equal(vm.runInContext("listCurrentHeight({phase:'current',key:'q:slide-queue',seconds:100})",context),67);
  assert.equal(vm.runInContext("listCurrentHeight({phase:'current',key:'q:other',seconds:100})",context),84,'not playing yet: full card');
  assert.equal(vm.runInContext("listCurrentHeight({phase:'next',seconds:100})",context),0);
  // Issue #113: late in a track (8 px of card left) the status keeps its row: the card stops sliding out at two rows
  // (57 px where nothing can be measured) as soon as the status is set, and goes on when it is cleared. A notice
  // holds no room, so an old one does not stop the card on later tracks.
  const card=code=>vm.runInContext(code+"; $('track-current').style.height",context);
  vm.runInContext(`document.documentElement.clientWidth=600; listMode=true; $('notice').textContent='';
    X={pos:()=>90,dur:()=>100,seek(){},play(){},pause(){}}; cur={queue_id:'slide-queue',videoId:'x',title:'t',artists:'a',duration:100}`,context);
  assert.equal(card("status(''); fit()"),'8px');
  assert.equal(card("status('Экстренная пауза · Можно продолжить')"),'57px','the status keeps its row at once');
  assert.equal(card("status('')"),'8px','and the card goes on when it is cleared');
  assert.equal(card("$('notice').textContent='Не удалось сыграть «t» · 2 · Пропускаю'; fit()"),'8px','a notice holds no room');
  // A card that has slid out to nothing is hidden, and a hidden row measures nothing. clockRowRoom() shows the card
  // for the reading, so the floor is the measured row (here it ends at 73 px under a title on two lines: 80 px), not
  // the 57 px of two rows.
  vm.runInContext(`(()=>{ const row=$('track-current'), none={top:0,bottom:0,height:0,left:0,right:0,width:0};
    globalThis.lateClock={classList:{contains:c=>c==='position'},dataset:{},parentElement:null,
      getBoundingClientRect:()=>row.hidden?none:{top:57,bottom:73,height:16,left:11,right:360,width:349}};
    row.getBoundingClientRect=()=>row.hidden?none:{top:0,bottom:8,height:8,left:0,right:376,width:376};
    row.querySelectorAll=()=>[lateClock];
    $('notice').textContent=''; X={pos:()=>100,dur:()=>100,seek(){},play(){},pause(){}}; status(''); fit() })()`,context);
  assert.equal(vm.runInContext("$('track-current').hidden",context),true,'the card has slid out');
  assert.equal(card("status('Экстренная пауза · Можно продолжить')"),'80px','a hidden card is measured, not guessed');
  assert.equal(vm.runInContext("$('track-current').hidden",context),false,'and shows again with the status');
  vm.runInContext("status(''); delete $('track-current').getBoundingClientRect; delete $('track-current').querySelectorAll; delete globalThis.lateClock",context);
  vm.runInContext("$('notice').textContent=''; document.documentElement.clientWidth=1200; listMode=false; fit()",context);
  // Issue #112: with no track the card that says so is fitted too. The card had slid out at the end of the last track
  // and hidden every row; "Нет готового трека" shows again (here its row ends at 27 px of the 64 px card).
  vm.runInContext(`(()=>{ document.documentElement.clientWidth=600; listMode=true;
    const card=$('track-current'), title=$('title');
    card.getBoundingClientRect=()=>({top:0,bottom:64,height:64,left:0,right:376,width:376});
    card.querySelectorAll=()=>[title]; title.dataset.room='none';
    title.getBoundingClientRect=()=>({top:9,bottom:27,height:18,left:11,right:120,width:109});
    cur=null; fit() })()`,context);
  assert.equal(vm.runInContext("$('track-current').style.height",context),'64px');
  assert.equal(vm.runInContext("$('title').dataset.room",context),undefined,'the card that says there is no track shows its rows');
  // When the status and a notice share the clock's row and it wraps onto a second line (here it ends at 65 px), the
  // card grows to hold it whole (7 px below the row, as above the title), and shrinks back once it fits again.
  vm.runInContext(`(()=>{ const card=$('track-current'), title=$('title');
    globalThis.clockRow={classList:{contains:c=>c==='position'},dataset:{},parentElement:null,
      getBoundingClientRect:()=>({top:33,bottom:65,height:32,left:11,right:360,width:349})};
    card.querySelectorAll=()=>[title,clockRow]; fit() })()`,context);
  assert.equal(vm.runInContext("$('track-current').style.height",context),'72px','a clock row on two lines makes the no-track card taller');
  assert.equal(vm.runInContext("clockRow.dataset.room",context),undefined,'and the status and the notice show');
  vm.runInContext("clockRow.getBoundingClientRect=()=>({top:33,bottom:49,height:16,left:11,right:360,width:349}); fit()",context);
  assert.equal(vm.runInContext("$('track-current').style.height",context),'64px','one line again: the card is 64 px again');
  vm.runInContext("delete $('track-current').getBoundingClientRect; delete $('track-current').querySelectorAll; delete globalThis.clockRow; document.documentElement.clientWidth=1200; listMode=false; fit()",context);
  finished = true;
  console.log('Browser contracts passed, including HTTP error recovery');
}).catch(error=>{console.error(error);process.exitCode=1});
