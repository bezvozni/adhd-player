// UI block: how the player picks (M73, the panel under the timeline). It reads what /api/next (selection, cur) and
// /api/stats already return and only describes them: nothing here changes the queue.
//
// A block is a part of the page that is replaced on its own: when this file changes, the page loads the new version
// and mounts it with the state() of the old one, without re-running the rest of the page code. mount(host, saved)
// gets everything it needs from the page through `host` and returns what the page may call. Blocks import nothing.
const ALGO_LABELS={experience:'Long-term listening',game:'This session',similarity:'Similar tracks',account:'Your library',
  intro:'Heard sound',session_mood:'Session mood',jev:'Jev labels',novelty:'Exploration',prior:'Initial rank',
  calibration:'Bet calibration'};
// /api/stats answers at once with the snapshot the worker has; an answer older than 5 s makes it collect a new one.
// A track change asks for a fresh collection (?fresh=1). With no track at all the panel still reads after 90 s, so an
// empty library is shown as empty and not as loading.
const ALGO_STATS_EVERY_MS=15000, ALGO_STATS_RECHECK_MS=6000, ALGO_NO_TRACK_WAIT_MS=90000;

export function mount(host, saved){
  const {$, esc, attr, stakeText, stakePoints, provenanceEntries, sourceDisplayTitle, platformName, queueKey,
         guest:GUEST, preview:PREVIEW}=host;
  let algoStats=saved?.stats??null, algoStatsKey=null, algoStatsAt=0, algoRecheckAt=0, algoStatsPending=false, algoSignature=null;
  let algoTrackKnown=!!saved?.trackKnown;   // false while the page still waits for its first track
  let algoWaitingSince=null;                 // when the panel first found no track
  function algoContributions(t){
    if(t?.bet_contributions&&typeof t.bet_contributions==='object') return t.bet_contributions;
    const saved=t?.bet_components||{};
    return {experience:saved.experience,game:saved.game,similarity:saved.similarity,
      prior:Number.isFinite(t?.bet_prior)?-t.bet_prior:undefined,account:Number.isFinite(saved.account)?saved.account+1:undefined};
  }
  const algoPoints=v=>{ const n=v*50; return (n>0?'+':n<0?'−':'')+Math.abs(n).toFixed(1) };
  function algoMode(sel){
    const trust=sel?.selection_trust;
    if(!Number.isFinite(trust)) return 'Mode: waiting for the first pick';
    const mode=trust>50?'Proven picks · '+(sel.selection_depth??1)+' planned ahead':'Exploring · picks among ready tracks';
    const options=Array.isArray(sel.exploration)?' · '+sel.exploration.length+' ready options':'';
    return mode+' · trust '+Math.round(trust)+'/100'+options+(sel.skip_burst?' · fast skips: searching wider':'');
  }
  function algoHealth(h){
    if(!h?.state) return '';
    if(h.state==='learning') return 'Learning ('+(h.moves??0)+' rated plays so far)';
    const signed=v=>Number.isFinite(v)?(v>0?'+':'')+v.toFixed(2):'—';
    return (h.state==='struggling'?'⚠ Skips are not improving picks':'Picks are holding')+': last '+signed(h.recent)+
      ' vs before '+signed(h.before)+(Number.isFinite(h.fast_skips)?' · fast skips '+Math.round(h.fast_skips*100)+'%':'');
  }
  function render(){
    const panel=$('algo-panel');
    panel.hidden=GUEST;
    if(GUEST) return;
    const stats=algoStats, sel=host.selection(), track=host.cur();
    const signature=JSON.stringify([track&&queueKey(track),track?.title,track?.artists,track?.bet_score,track?.bet_mood,
      track?.bet_contributions,track?.bet_components,track?.sources,sel?.selection_trust,sel?.selection_depth,
      sel?.selection_metrics,sel?.skip_burst,sel?.exploration?.length,stats?.bet_history,stats?.health,stats?.sources,
      stats?.counts,stats?.selection_metrics]);
    if(signature===algoSignature) return;
    algoSignature=signature;
    const percent=v=>Number.isFinite(v)?Math.round(v)+'%':'—';
    const metrics=sel?.selection_metrics??stats?.selection_metrics;
    const summary=[algoMode(sel)];
    if(metrics) summary.push('Catalog '+(metrics.catalog_size??'—')+' · heard '+percent(metrics.listened_percent)+
      ' of each track · bets '+percent(metrics.bet_accuracy_percent)+' accurate'+(metrics.bet_count?' ('+metrics.bet_count+')':''));
    const health=algoHealth(stats?.health);
    if(health) summary.push(health);
    $('algo-summary').textContent=summary.join(' · ');
    $('algo-summary').dataset.health=stats?.health?.state||'';
    $('algo-summary').title=summary.join('\n');

    let now='<h2>Why this track</h2>';
    if(!track) now+='<p class="algo-line">Waiting for a track.</p>';
    else{
      const name=[track.artists,track.title].filter(Boolean).join(' — ')||'Track';
      now+='<p class="algo-line" title="'+attr(name)+'"><strong>'+esc(name)+'</strong></p>';
      now+='<p class="algo-line">'+(Number.isFinite(track.bet_score)?'Bet '+esc(stakeText(track.bet_score))+' of 100':
        'No bet: an exploration pick')+(typeof track.bet_mood==='string'?' · mood '+esc(track.bet_mood.replaceAll('_',' ')):'')+'</p>';
      const parts=algoContributions(track);
      const shown=Object.entries(ALGO_LABELS).filter(([key])=>Number.isFinite(parts[key])&&parts[key]!==0)
        .sort(([a],[b])=>Math.abs(parts[b])-Math.abs(parts[a])).slice(0,6);
      const largest=Math.max(...shown.map(([key])=>Math.abs(parts[key])),0);   // bars are relative to the strongest signal
      const rows=shown.map(([key,label])=>{
          const v=parts[key], width=50*Math.abs(v)/largest;
          return '<tr data-signal="'+key+'"><td>'+esc(label)+'</td><td class="algo-bar-cell"><span class="algo-bar"><i data-sign="'+(v<0?'-':'+')+
            '" style="'+(v<0?'right:50%':'left:50%')+';width:'+width.toFixed(1)+'%"></i></span></td><td>'+algoPoints(v)+'</td></tr>';
        }).join('');
      now+=rows?'<table class="algo-table" aria-label="What moved the bet, in points of 100">'+rows+'</table>':
        '<p class="algo-line">No signal breakdown recorded for this track.</p>';
      now+=provenanceEntries({...track,phase:'current'}).slice(0,3)
        .map(s=>'<p class="algo-line" title="'+attr(s.label)+'">From '+esc(s.label)+'</p>').join('');
    }
    $('algo-current').innerHTML=now;

    const history=(stats?.bet_history||[]).slice(-8).reverse();
    $('algo-recent').innerHTML='<h2>Recent bets → what happened</h2>'+(history.length?
      '<table class="algo-table"><tr><td></td><td>Bet</td><td>Heard</td></tr>'+history.map(t=>{
        const bet=stakePoints(t.bet_score), got=stakePoints(t.reward), close=bet!==null&&got!==null&&Math.abs(bet-got)<=25;
        return '<tr><td title="'+attr(t.title||t.videoId||'')+'">'+esc(t.title||t.videoId||'Track')+'</td><td>'+stakeText(t.bet_score)+
          '</td><td class="'+(close?'algo-hit':'algo-miss')+'">'+stakeText(t.reward)+'</td></tr>';
      }).join('')+'</table>':'<p class="algo-line">'+(stats?'No rated plays yet.':'Loading…')+'</p>');

    const sources=[...(stats?.sources||[])].filter(r=>r.ready||r.liked||r.skipped||r.played)
      .sort((a,b)=>(b.ready||0)-(a.ready||0)||(b.played||0)-(a.played||0)).slice(0,8);
    $('algo-sources').innerHTML='<h2>Sources feeding the picks</h2>'+(sources.length?
      '<table class="algo-table"><tr><td></td><td title="Tracks ready to play">Ready</td><td>👍</td><td>👎</td></tr>'+sources.map(r=>{
        const title=sourceDisplayTitle(String(r.source||r.title||r.key||'Source')), platform=platformName(r.platform);
        const name=title.startsWith(platform.split(' ')[0])?title:platform+' · '+title;
        return '<tr><td title="'+attr(name)+'">'+esc(name)+'</td><td>'+(r.ready??0)+'</td><td>'+(r.liked??0)+'</td><td>'+(r.skipped??0)+'</td></tr>';
      }).join('')+'</table>'+(stats?.counts?'<p class="algo-line">Pool '+stats.counts.pool+' · 👍 '+stats.counts.liked+' · 👎 '+stats.counts.disliked+'</p>':''):
      '<p class="algo-line">'+(stats?'No source has ready tracks.':'Loading…')+'</p>');
  }
  // Read the stats when the track changes (twice: the first answer is the snapshot the worker already had, and asking
  // with ?fresh=1 makes it collect a new one), after a like, and every 15 s. Not before the first track is known, the
  // worker is busy picking it, unless no track has come for 90 s.
  async function refresh(){
    if(GUEST||PREVIEW||algoStatsPending||!host.alive()) return;
    const cur=host.cur();
    const now=host.now();
    if(cur) algoTrackKnown=true;
    else if(!algoTrackKnown&&now-(algoWaitingSince??=now)<ALGO_NO_TRACK_WAIT_MS) return;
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
    recheckSoon(ms=0){ algoRecheckAt=host.now()+ms },                 // a like asks for a fresh read
    reset(){ algoStats=null; algoSignature=null },
    state:()=>({stats:algoStats, recheckAt:algoRecheckAt, trackKnown:algoTrackKnown})};
}
