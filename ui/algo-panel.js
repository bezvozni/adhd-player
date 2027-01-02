// UI block: how the player picks (M73, the panel under the timeline). It reads what /api/next (selection, cur) and
// /api/stats already return and only describes them: nothing here changes the queue.
//
// A block is a part of the page that is replaced on its own: when this file changes, the page loads the new version
// and mounts it with the state() of the old one, without re-running the rest of the page code. mount(host, saved)
// gets everything it needs from the page through `host` and returns what the page may call. Blocks import nothing.
// #538 (the owner, 2027-01-01): every line in Russian, short and plain, and about how the picks probe the listener
// now: how long each play was held against the usual skip, which sound that pulls the next pick toward or away from,
// and the chance to keep a track against how many were really kept. Nothing here decides anything: the pulls and the
// ranking of the options are the page's own (rememberMood, recentMoodScore), handed over by the host.
const ALGO_LABELS={experience:'Долгий опыт',game:'Эта сессия',similarity:'Похожие треки',account:'Твоя библиотека',
  intro:'Начало трека',session_mood:'Настроение сессии',jev:'Метки Джефа',novelty:'Новизна',prior:'Исходный ранг',
  calibration:'Поправка ставки'};
const SOURCE_KINDS={search:'поиск',playlist:'плейлист',playlists:'плейлист',home:'главная',radio:'радио',foryou:'лента',
  related:'похожие',recommendations:'рекомендации',saved:'библиотека',liked:'лайки',history:'история',top:'топ',
  artist_catalog:'каталог исполнителя',artist:'каталог исполнителя'};
// /api/stats answers at once with the snapshot the worker has; an answer older than 5 s makes it collect a new one.
// A track change asks for a fresh collection (?fresh=1). The panel reads also before the first track. After a worker
// start the worker itself starts no collection until its first pick has answered (player.stats); a page opened later,
// on a worker that has been running, gets the usual background collection beside its first /api/next.
const ALGO_STATS_EVERY_MS=15000, ALGO_STATS_RECHECK_MS=6000;
const FIT_SLACK_PX=4, SHARE_ROWS=3, MAX_SHARE_ROUNDS=40;
const LISTENED_ROWS=15, OPTION_ROWS=12, SOUND_LINES=2, PULL_LINES=3;

// 640 мс, 2,4 с, 38 с, 1:20: below a second every millisecond shows (#506).
export function heldText(ms){
  if(!Number.isFinite(ms)||ms<0) return '—';
  if(ms<1000) return Math.round(ms)+' мс';
  if(ms<10000) return (Math.floor(ms/100)/10).toFixed(1).replace('.',',')+' с';
  if(ms<60000) return Math.floor(ms/1000)+' с';
  const s=Math.floor(ms/1000);
  return Math.floor(s/60)+':'+String(s%60).padStart(2,'0');
}
const plural=(n,one,few,many)=>{ const a=Math.abs(n)%100, b=a%10; return a>10&&a<20?many:b===1?one:b>=2&&b<=4?few:many };
const countText=n=>n>=10000?Math.round(n/1000)+' тыс.':String(n);
const percentText=v=>Number.isFinite(v)?Math.round(v)+'%':'—';
const pullText=v=>(v>0?'▲ ':v<0?'▼ ':'')+Math.round(Math.abs(v)*100);
// What the page measured itself at the key changes from one skip to the next by milliseconds: marked data-live, always
// at the end of its line or in a cell of its own, so a picture test can leave it out without moving anything else.
const live=text=>'<span data-live>'+text+'</span>';
const cls=name=>name?' class="'+name+'"':'';
// plays.at, SQLite's datetime('now'): 'YYYY-MM-DD HH:MM:SS' in UTC. NaN when there is none.
const recordedAt=t=>typeof t?.at==='string'?Date.parse(t.at.replace(' ','T')+'Z'):NaN;
const median=list=>{ const s=[...list].sort((a,b)=>a-b); return s.length?s.length%2?s[(s.length-1)/2]:(s[s.length/2-1]+s[s.length/2])/2:null };

export function mount(host, saved){
  const {$, esc, attr, stakeText, betContributions, platformName, queueKey, guest:GUEST, preview:PREVIEW}=host;
  let algoStats=saved?.stats??null, algoStatsKey=null, algoStatsAt=0, algoRecheckAt=0, algoStatsPending=false, algoSignature=null;
  const algoPoints=v=>{ const n=v*50; return (n>0?'+':n<0?'−':'')+Math.abs(n).toFixed(1) };
  // A page older than this block hands over no options or reactions (the block can load a moment before the page
  // code is replaced): the panel then draws without them.
  const options=()=>{ try{ return host.options?.()||[] }catch{ return [] } };
  const reactions=()=>{ try{ return [...(host.reactions?.()||[])] }catch{ return [] } };
  const moodScore=t=>{ try{ const v=host.moodScore?.(t); return Number.isFinite(v)?v:null }catch{ return null } };
  const keepPercent=t=>Number.isFinite(t?.keep_chance)?Math.round(Math.max(0,Math.min(1,t.keep_chance))*100):null;
  const quote=t=>'«'+(t?.title||t?.videoId||'трек')+'»';
  function algoMode(sel, offered){
    const trust=sel?.selection_trust;
    if(!Number.isFinite(trust)) return 'Жду первого подбора';
    const depth=sel.selection_depth??1;
    const parts=[trust>50?'Уверенный подбор · на '+depth+' '+plural(depth,'трек','трека','треков')+' вперёд':'Ищу новое среди скачанных'];
    if(offered) parts.push('наготове '+offered+' '+plural(offered,'вариант','варианта','вариантов'));
    if(sel.skip_burst) parts.push('быстрые пропуски: ищу шире');
    parts.push('доверие '+Math.round(trust)+' из 100');
    return parts.join(' · ');
  }
  // #566 (the owner, 2027-01-01): the player's main job is that tracks are heard through, so its finish rate leads
  // the panel: the listening session in full, the last day and week as percentages.
  function finishText(f){
    const counted=w=>Number.isFinite(w?.done)&&Number.isFinite(w?.plays)&&w.plays>0&&w.done>=0&&w.done<=w.plays;
    const share=w=>counted(w)?Math.round(100*w.done/w.plays)+'%':null;
    const parts=[];
    if(counted(f?.session)) parts.push('Дослушано в этой сессии '+f.session.done+' из '+f.session.plays+' ('+share(f.session)+')');
    if(share(f?.day)) parts.push((parts.length?'':'Дослушано ')+'за сутки '+share(f.day));
    if(share(f?.week)) parts.push((parts.length?'':'Дослушано ')+'за неделю '+share(f.week));
    return parts.join(' · ');
  }
  function algoHealth(h){
    if(!h?.state) return '';
    if(h.state==='learning') return 'учусь: '+(h.moves??0)+' '+plural(h.moves??0,'оценённое прослушивание','оценённых прослушивания','оценённых прослушиваний');
    const fast=Number.isFinite(h.fast_skips)?'быстрых пропусков '+Math.round(h.fast_skips*100)+'%':'';
    return [h.state==='struggling'?'⚠ пропуски пока не улучшают подбор':'',fast].filter(Boolean).join(' · ');
  }
  // Where the track was found, in words: «YouTube Music · радио Bonobo». A source's own title often names its platform
  // and kind already («YouTube Music: радио Bonobo»).
  function origins(track){
    const all=(track.sources||[]).filter(s=>!['historical','legacy'].includes(s.kind));
    const lines=all.slice(0,2).map(s=>{
      const platform=platformName(s.platform), title=String(s.title||'');
      if(title.startsWith(platform.split(' ')[0])) return title.replace(/^([^:]+):\s*/,'$1 · ');
      return [platform,SOURCE_KINDS[s.kind],title&&'«'+title+'»'].filter(Boolean).join(' · ');
    });
    if(!lines.length&&track.source) lines.push(platformName(track.platform)+' · «'+track.source+'»');
    return lines;
  }
  // The latest plays, newest first: what the page saw at the key (a skip reaches the worker's plays some seconds
  // later), then the worker's record. Each carries how long it was held and the pull it gives: the page's weight
  // where the page has it (the immediate choice of the next option reads it), else the worker's score of the play.
  function listened(stats){
    const seen=reactions().reverse();
    const record=Array.isArray(stats?.listening)?stats.listening:
      (stats?.bet_history||[]).slice().reverse().map(t=>({...t,outcome:null}));
    const byKey=new Map();
    for(const r of seen){ const key=r.track?.queue_id??r.track?.videoId; if(!byKey.has(key)) byKey.set(key,r) }   // the newest
    const recorded=new Set(record.map(t=>t.queue_id??t.videoId));
    // A reaction the record lacks is not recorded yet, unless the record is full and the reaction is older than its
    // oldest play: then unheard skips (which leave no reaction on the page) pushed it out (review of #538). The page
    // sends its events in order, so a play recorded after a reaction was made came from a key pressed before it.
    // plays.at is the worker's UTC second, on the same computer as the page's clock.
    // Also settled: one older than a reaction whose play is recorded, since its event went out before that one's
    // (recorded and pushed out, or lost when the worker restarted).
    const full=record.length>=LISTENED_ROWS, oldest=full?recordedAt(record.at(-1)):NaN;
    const keyOf=r=>r.track?.queue_id??r.track?.videoId;
    const settledUntil=Math.max(-Infinity,...seen.filter(r=>recorded.has(keyOf(r))&&Number.isFinite(r.at)).map(r=>r.at));
    const unrecorded=r=>r.track&&!recorded.has(keyOf(r))&&(!Number.isFinite(r.at)||r.at>settledUntil&&
      (!Number.isFinite(oldest)||r.at>=oldest));
    const heldMs=(t,r)=>Number.isFinite(r?.ms)&&r.ms>0?r.ms:Number.isFinite(t?.reaction_ms)&&t.reaction_ms>0?t.reaction_ms:
      Number.isFinite(t?.dwell_s)?t.dwell_s*1000:null;
    const rows=[];
    const shown=new Set();   // a like and the skip or end of the same track make one row, the newest
    for(const r of seen) if(unrecorded(r)&&!shown.has(r.track.queue_id??r.track.videoId)&&shown.add(r.track.queue_id??r.track.videoId))
      rows.push({fresh:true,title:r.track.title,videoId:r.track.videoId,kept:r.kind==='end',liked:r.kind==='like',skip:['early','alt_x'].includes(r.kind),
        ms:heldMs(null,r),pull:r.weight,reaction:r});
    for(const t of record){
      const r=byKey.get(t.queue_id??t.videoId);
      rows.push({title:t.title,videoId:t.videoId,kept:t.outcome==='done',unheard:t.outcome==='unheard',
        skip:['early','alt_x'].includes(t.outcome),ms:t.outcome==='unheard'?0:heldMs(t,r),
        pull:Number.isFinite(r?.weight)?r.weight:Number.isFinite(t.reward)?t.reward:null,reaction:r});
    }
    return rows.slice(0,LISTENED_ROWS);
  }
  // Is a recent play's sound known? An option carries its likeness to it, or it carried its own likeness when offered.
  const soundKnown=(track,offered)=>!!track&&(Object.keys(track.sound_near||{}).length>0||offered.some(o=>Number.isFinite(o.sound_near?.[track.videoId])));
  function render(){
    const panel=$('algo-panel');
    panel.hidden=GUEST;
    if(GUEST) return;
    const stats=algoStats, sel=host.selection(), track=host.cur(), offered=options(), seen=reactions();
    const scored=offered.map(t=>({t,score:moodScore(t)}));
    const chosen=host.nextChoice?.()??null;
    const signature=JSON.stringify([track&&queueKey(track),track?.title,track?.artists,track?.bet_score,track?.keep_chance,
      track?.bet_contributions,track?.bet_components,track?.sources,track?.source,track?.sound_near,track?.why_pick,
      sel?.selection_trust,sel?.selection_depth,sel?.selection_metrics,sel?.skip_burst,
      scored.map(({t,score})=>[t.videoId,t.title,t.keep_chance,score===null?null:Math.round(score*100),Object.keys(t.sound_near||{}).length]),
      chosen,seen.map(r=>[r.track?.queue_id??r.track?.videoId,r.weight,r.ms,r.kind]),
      stats?.listening,stats?.bet_history,stats?.health,stats?.sound,stats?.selection_metrics,stats?.finish_rate]);
    if(signature===algoSignature){ fitRows(); return }
    algoSignature=signature;
    const metrics=sel?.selection_metrics??stats?.selection_metrics;
    const finished=finishText(stats?.finish_rate);
    const health=algoHealth(stats?.health);
    // The summary keeps two lines: the finish rate first, then a warning, then the rest (review of #566).
    const summary=[...(finished?[finished]:[]),...(health?[health]:[]),algoMode(sel,offered.length)];
    if(metrics){
      if(Number.isFinite(metrics.catalog_size)) summary.push('в каталоге '+countText(metrics.catalog_size));
      if(Number.isFinite(metrics.listened_percent)) summary.push('слушаешь в среднем '+percentText(metrics.listened_percent)+' трека');
    }
    $('algo-summary').textContent=summary.join(' · ');
    $('algo-summary').dataset.health=stats?.health?.state||'';
    $('algo-summary').title=summary.join('\n');

    const rows=listened(stats);
    // The usual skip: the median hold of the recorded skips; the page's own only until the worker has recorded some.
    const skipMs=list=>list.filter(r=>r.skip&&Number.isFinite(r.ms)&&r.ms>0).map(r=>r.ms);
    const usual=median(skipMs(rows.filter(r=>!r.fresh)))??median(skipMs(rows));

    let now='<h2>Почему этот трек</h2>';
    if(!track) now+='<p class="algo-line">Жду трек</p>';
    else{
      const name=[track.artists,track.title].filter(Boolean).join(' — ')||'Трек';
      now+='<p class="algo-line" title="'+attr(name)+'"><strong>'+esc(name)+'</strong></p>';
      const keep=keepPercent(track);
      now+='<p class="algo-line">'+(keep!==null?'Шанс дослушать '+keep+'%':Number.isFinite(track.bet_score)?
        'Ставка '+esc(stakeText(track.bet_score))+' из 100':'Пробный трек, без ставки')+'</p>';
      if(track.favourite) now+='<p class="algo-line">Уже был дослушан раньше</p>';
      if(track.vocal_last) now+='<p class="algo-line">С вокалом: стоит после всех без вокала</p>';
      // Which recent plays it sounds like, strongest pull first: the reason the page's choice leaned to it.
      const near=track.sound_near||{};
      const named=new Set();   // each recent track once, its newest reaction
      const alike=[...seen].reverse().filter(r=>r.track&&r.track.videoId!==track.videoId&&Number.isFinite(near[r.track.videoId])&&Number.isFinite(r.weight)&&
          !named.has(r.track.videoId)&&named.add(r.track.videoId))
        .map(r=>({r,likeness:near[r.track.videoId]})).sort((a,b)=>Math.abs(b.r.weight*b.likeness)-Math.abs(a.r.weight*a.likeness))
        .slice(0,SOUND_LINES);
      for(const {r,likeness} of alike){
        const how=r.kind==='end'?'дослушанный':r.kind==='like'?'с лайком':r.weight>0?'который звучал '+live(heldText(r.ms)):'пропущенный за '+live(heldText(r.ms));
        const line=esc((likeness>=0?'Звучит как ':'Звучит иначе, чем ')+quote(r.track)+', ')+how;
        now+='<p class="algo-line '+(r.weight*likeness>0?'algo-hit':'algo-miss')+'">'+line+'</p>';
      }
      if(!alike.length) now+='<p class="algo-line algo-dim">'+(Object.keys(near).length?'Звучание измерено, сравнить пока не с чем':
        'Звучание этого трека не измерено')+'</p>';
      // The page's betContributions, the same one the track card reads; a page older than this block has none.
      const parts=betContributions?.(track)??{};
      const shown=Object.entries(ALGO_LABELS).filter(([key])=>Number.isFinite(parts[key])&&parts[key]!==0)
        .sort(([a],[b])=>Math.abs(parts[b])-Math.abs(parts[a])).slice(0,6);
      const largest=Math.max(...shown.map(([key])=>Math.abs(parts[key])),0);   // bars are relative to the strongest signal
      const bars=shown.map(([key,label])=>{
          const v=parts[key], width=50*Math.abs(v)/largest;
          return '<tr data-signal="'+key+'"><td>'+esc(label)+'</td><td class="algo-bar-cell"><span class="algo-bar"><i data-sign="'+(v<0?'-':'+')+
            '" style="'+(v<0?'right:50%':'left:50%')+';width:'+width.toFixed(1)+'%"></i></span></td><td>'+algoPoints(v)+'</td></tr>';
        }).join('');
      if(bars) now+='<table class="algo-table" aria-label="Что сдвинуло ставку, в очках из 100">'+bars+'</table>';
      if(track.why_pick) now+='<p class="algo-line algo-dim" title="'+attr(track.why_pick)+'">Расчёт: '+esc(track.why_pick)+'</p>';
      now+=origins(track).map(line=>'<p class="algo-line" title="'+attr(line)+'">Откуда: '+esc(line)+'</p>').join('');
    }
    $('algo-current').innerHTML=now;

    // How the latest tracks were heard: audible time up to the skip key; green when longer than the usual skip.
    let heard='<h2>Последние прослушивания</h2>';
    if(rows.length){
      // A worker older than #538 sends no outcomes: no kept count then.
      const kept=rows.filter(r=>r.kept).length, known=Array.isArray(stats?.listening);
      const said=[usual!==null?'Обычно пропускаешь через '+heldText(usual):'',known?'дослушано '+kept+' из '+rows.length:''].filter(Boolean);
      if(said.length) heard+='<p class="algo-line">'+said.join(' · ')+'</p>';
      const chances=[track,...offered].map(keepPercent).filter(v=>v!==null);
      if(chances.length) heard+='<p class="algo-line">Шанс дослушать сейчас в среднем '+Math.round(chances.reduce((a,b)=>a+b,0)/chances.length)+'%</p>';
      heard+='<table class="algo-table"><tr class="algo-head"><td></td><td class="algo-wide" title="Сколько звучал до пропуска">Звучал</td>'+
        '<td title="Куда тянет подбор к его звучанию: ▲ к нему, ▼ от него">Тяга</td></tr>'+rows.map(r=>{
          const held=r.kept?'целиком':r.unheard?'не звучал':heldText(r.ms), at=r.fresh?' data-live':'';
          const heldClass=r.kept||r.liked||(usual!==null&&Number.isFinite(r.ms)&&r.ms>usual)?'algo-hit':
            usual!==null&&Number.isFinite(r.ms)&&r.ms<usual?'algo-miss':'';
          const pull=Number.isFinite(r.pull)?'<td'+cls(r.pull>0?'algo-hit':r.pull<0?'algo-miss':'')+at+'>'+pullText(r.pull)+'</td>':'<td>·</td>';
          return '<tr><td title="'+attr(r.title||r.videoId||'')+'">'+esc(r.title||r.videoId||'Трек')+'</td><td'+cls(heldClass)+at+'>'+held+'</td>'+pull+'</tr>';
        }).join('')+'</table>';
    }else heard+='<p class="algo-line">'+(stats?'Ещё ничего не прослушано':'Загружаю…')+'</p>';
    $('algo-recent').innerHTML=heard;

    // The sound side: how much of the archive the picks can hear, whose sound pulls, and how the options rank by it.
    let sound='<h2>Звучание</h2>';
    const measured=stats?.sound?.measured;
    if(Number.isFinite(measured)) sound+='<p class="algo-line">Подбор знает звучание '+countText(measured)+' '+(measured>=10000?'треков':plural(measured,'трека','треков','треков'))+'</p>';
    if(offered.length) sound+='<p class="algo-line">Звучание известно у '+offered.filter(t=>Object.keys(t.sound_near||{}).length).length+' из '+
      offered.length+' '+plural(offered.length,'варианта','вариантов','вариантов')+'</p>';
    const pulls=seen.filter(r=>r.track&&Number.isFinite(r.weight)&&r.weight!==0).reverse();
    // The latest few, newest first, as the page weighs them (the older a play, the less it pulls). Whether a hold pulls
    // or pushes turns on its milliseconds against the usual skip, so the whole line is live.
    const lines=pulls.slice(0,PULL_LINES);
    for(const r of lines){
      const held=r.kind==='end'?'дослушан':r.kind==='like'?'лайк':heldText(r.ms);
      const line=(r.weight>0?'Тянет к ':'Уводит от ')+quote(r.track)+(soundKnown(r.track,track?[track,...offered]:offered)?'':' (звук не измерен)')+' · '+held;
      sound+='<p class="algo-line '+(r.weight>0?'algo-hit':'algo-miss')+'">'+live(esc(line))+'</p>';
    }
    if(!lines.length) sound+='<p class="algo-line algo-dim">В этой сессии ещё нет пропусков и дослушанных</p>';
    const ranked=scored.sort((a,b)=>(b.score??-Infinity)-(a.score??-Infinity)).slice(0,OPTION_ROWS);
    if(ranked.length) sound+='<table class="algo-table" aria-label="Варианты наготове, по тяге звучания"><tr class="algo-head"><td>Дальше</td>'+
      '<td title="Шанс дослушать">Шанс</td><td title="Насколько похож на удержанное и не похож на пропущенное">Тяга</td></tr>'+ranked.map(({t,score})=>{
        const name=(t.videoId===chosen?'▸ ':'')+(t.title||t.videoId||'Трек'), keep=keepPercent(t);
        // The order follows the pulls, so after a skip the whole row is live.
        return '<tr'+(seen.length?' data-live':'')+'><td title="'+attr(name)+'">'+esc(name)+'</td><td>'+(keep===null?'—':keep+'%')+'</td><td'+
          cls(score>0?'algo-hit':score<0?'algo-miss':'')+'>'+(score===null||score===0?'·':pullText(score))+'</td></tr>';
      }).join('')+'</table>';
    ($('algo-sound')??$('algo-sources')).innerHTML=sound;
    fitRows();
  }
  // The panel takes the room the cards leave, which can end in the middle of a line. A line or a table row that does
  // not fit whole is left out (data-cut), from the bottom up, so the panel never shows half a row (#384); a section
  // that keeps only its heading goes whole. Where the sections stand one under another (a narrow panel), an upper
  // section gives up its last rows, down to SHARE_ROWS, until the section under it shows SHARE_ROWS rows too, so a
  // long list of bets does not push the sources out (#423). Measured again when the panel's size or contents change.
  let fitKey=null;
  // The panel's height also changes without a render, while the cards above it glide to their new size.
  const resized=typeof globalThis.ResizeObserver==='function'?new ResizeObserver(()=>fitRows()):null;
  resized?.observe($('algo-panel'));
  const content=el=>el.tagName!=='H2'&&!el.classList.contains('algo-head');
  const isCut=el=>'cut' in el.dataset;
  function fitRows(){
    const panel=$('algo-panel');
    if(panel.hidden||typeof panel.getBoundingClientRect!=='function'||typeof panel.querySelectorAll!=='function') return;
    const box=panel.getBoundingClientRect();
    const key=algoSignature+'|'+Math.round(box.width)+'|'+Math.round(box.height);
    if(key===fitKey) return;
    fitKey=key;
    const items=[...panel.querySelectorAll('#algo-summary, #algo-columns h2, #algo-columns .algo-line, #algo-columns tr')];
    const sections=[...panel.querySelectorAll('#algo-columns>section')].map(node=>({node,own:[...node.querySelectorAll('h2, .algo-line, tr')]}));
    const given=new Set();   // rows an upper section gave up for the one under it
    const fit=()=>{
      for(const el of items) if(given.has(el)) el.dataset.cut=''; else delete el.dataset.cut;
      // In page order: leaving one out moves the later ones up, so each is measured after the ones before it. The last
      // 4 px of a line or row are empty (a row's padding and border, the room under a line's letters), so they may go.
      for(const el of items) if(!given.has(el)&&el.getBoundingClientRect().bottom>box.bottom+FIT_SLACK_PX) el.dataset.cut='';
    };
    fit();
    for(let round=0;round<MAX_SHARE_ROUNDS;round++){
      const shown=sections.map(({own})=>own.filter(el=>content(el)&&!isCut(el)));
      let giver=null;
      for(let lower=1;lower<sections.length&&!giver;lower++){
        const wants=Math.min(SHARE_ROWS,sections[lower].own.filter(content).length);
        if(shown[lower].length>=wants) continue;
        const top=sections[lower].node.getBoundingClientRect().top;
        for(let upper=lower-1;upper>=0;upper--){
          const above=sections[upper].node.getBoundingClientRect().bottom<=top+1;   // in the same column, above it
          if(above&&shown[upper].length>SHARE_ROWS){ giver={own:sections[upper].own,row:shown[upper].at(-1)}; break }
        }
      }
      if(!giver) break;
      // The row and every row after it in its section: a cut row below it must not slide up into the room it frees.
      for(const el of giver.own.slice(giver.own.indexOf(giver.row))) given.add(el);
      fit();
    }
    for(const {own} of sections){
      if(own.some(el=>!isCut(el)&&content(el))) continue;
      for(const el of own) el.dataset.cut='';
    }
  }
  // Read the stats when the track changes (twice: the first answer is the snapshot the worker already had, and asking
  // with ?fresh=1 makes it collect a new one), after a like, and every 15 s.
  async function refresh(){
    if(GUEST||PREVIEW||algoStatsPending||!host.alive()) return;
    const cur=host.cur();
    const now=host.now();
    const key=cur?queueKey(cur):'';
    const changed=key!==algoStatsKey, recheck=algoRecheckAt&&now>=algoRecheckAt;
    if(!changed&&!recheck&&now<algoStatsAt+ALGO_STATS_EVERY_MS) return;
    const again=changed?now+ALGO_STATS_RECHECK_MS:0;
    algoRecheckAt=again;
    algoStatsPending=true;
    try{
      const data=await host.api(changed&&cur?'/api/stats?fresh=1':'/api/stats');
      if(data&&typeof data==='object'&&!Array.isArray(data)){ algoStats=data; render() }
    }catch{
      // Keep the last numbers until the next read.
    }finally{
      // The wait for the next read counts from the end of this one, answered or not: a slow or failing worker is not
      // asked again at once. An answer that took longer than the second read's delay needs no second read either.
      algoStatsKey=key; algoStatsAt=host.now();
      if(algoRecheckAt===again&&again<=algoStatsAt) algoRecheckAt=0;
      algoStatsPending=false;
    }
  }
  return {render, refresh,
    dispose(){ resized?.disconnect() },
    remounted(){ resized?.observe($('algo-panel')) },   // also when the page brings this version back after a newer one failed
    recheckSoon(ms=0){ algoRecheckAt=host.now()+ms },                 // a like asks for a fresh read
    reset(){ algoStats=null; algoSignature=null; fitKey=null },
    state:()=>({stats:algoStats, recheckAt:algoRecheckAt})};
}
