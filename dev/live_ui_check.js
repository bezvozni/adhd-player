const {chromium}=require('playwright'); const fs=require('fs');
// Browser check of the live UI swap (M58). Run: python dev/live_ui_server.py /tmp/live/page.html  (copy player.html there first), then node dev/live_ui_check.js
const PAGE='/tmp/live/page.html';
(async()=>{
  const b=await chromium.launch({args:['--autoplay-policy=no-user-gesture-required']});
  const p=await b.newPage(); const errors=[];
  p.on('pageerror',e=>errors.push(String(e))); p.on('console',m=>{ if(m.type()==='error') errors.push(m.text()) });
  await p.goto('http://127.0.0.1:8799/');
  await p.waitForTimeout(4000);
  const state=()=>p.evaluate(()=>({marker:window.__marker, title:document.title, gens:playerLive.generations,
    t:document.getElementById('title')?.textContent, time:playerLive.inspect().B.local.audio?.currentTime, paused:playerLive.inspect().B.local.audio?.paused,
    src:playerLive.inspect().B.local.audio?.src, bg:getComputedStyle(document.body).backgroundColor, banner:document.getElementById('live-test')?.textContent, err:playerLive.lastError}));
  await p.evaluate(()=>{ window.__marker='same page'; window.__audio=playerLive.inspect().B.local.audio });
  console.log('before', await state());
  // 1. style only
  let html=fs.readFileSync(PAGE,'utf8');
  fs.writeFileSync(PAGE, html.replace('body{margin:0;min-width:0;background:#090909}','body{margin:0;min-width:0;background:#203040}'));
  await p.waitForTimeout(2500); console.log('css', await state());
  // 2. markup + code
  html=fs.readFileSync(PAGE,'utf8');
  fs.writeFileSync(PAGE, html.replace('<main id="player-shell">','<main id="player-shell"><p id="live-test">new markup</p>')
                             .replace("const APP_NAME='ADHD Player';","const APP_NAME='Live Player';"));
  await p.waitForTimeout(2500); const s2=await state(); console.log('code', s2);
  console.log('same audio object:', await p.evaluate(()=>window.__audio===playerLive.inspect().B.local.audio));
  // 3. broken code -> rollback, music continues
  html=fs.readFileSync(PAGE,'utf8');
  fs.writeFileSync(PAGE, html.replace("const APP_NAME='Live Player';","const APP_NAME='Broken'; undefinedThing();"));
  await p.waitForTimeout(2500); console.log('broken', await state());
  // 4. next track works after swaps (ended handler wired in new gen)
  fs.writeFileSync('/tmp/live/cmd','next');
  await p.waitForTimeout(2500); console.log('after end', await state());
  console.log('errors', errors.slice(0,5));
  await b.close();
})();
