// UI block: the selection lab in the diagnostics (?dev) — the recorded parts of the current track's bet.
// See ui/README.md for what a block is.
export function mount(host){
  const {$, esc, stakeText, queueKey, devPanels:DEV_PANELS}=host;
  let selectionLabSignature=null;
  function render(){
    const guest=host.guest(), cur=host.cur();
    $('selection-lab').hidden=guest||!DEV_PANELS;
    if(guest||!DEV_PANELS) return;
    const panel=$('selection-work');
    if(!cur){ panel.textContent='Waiting for a track.'; selectionLabSignature=null; return }
    const parts=cur.bet_contributions??{};
    const labels={experience:'Long-term listening',game:'Recent session',similarity:'Similar tracks',
      account:'Connected library',intro:'Heard sound',session_mood:'Current session mood',
      jev:'Jev track labels × local reactions',novelty:'Exploration',prior:'Prior',calibration:'Bet calibration'};
    const signature=JSON.stringify([queueKey(cur),cur.title,cur.artists,cur.bet_score,cur.bet_mood,parts]);
    if(signature===selectionLabSignature) return;
    selectionLabSignature=signature;
    const points=value=>{const n=value*50;return (n>0?'+':'')+n.toFixed(1)};
    const rows=Object.entries(labels).filter(([key])=>Number.isFinite(parts[key]))
      .map(([key,label])=>'<tr><td>'+esc(label)+'</td><td>'+points(parts[key])+'</td></tr>').join('');
    const signal=typeof cur.bet_mood==='string'?cur.bet_mood.replaceAll('_',' '):'Not recorded';
    panel.innerHTML='<p><strong>'+esc([cur.title,cur.artists].filter(Boolean).join(' — '))+'</strong></p>'+
      '<p>Task: classify the track’s character and energy using public metadata and measured sound summaries. Personal reactions stay local.</p>'+
      '<p>Taste is longer-term preference. Current mood is temporary session evidence; neither is the same as a track’s Jev label.</p>'+
      '<p>Bet: '+(Number.isFinite(cur.bet_score)?esc(stakeText(cur.bet_score)):'Not recorded')+
      ' · Strongest contributing Jev label: '+esc(signal)+'</p>'+
      (rows?'<table><caption>Recorded contributions · bet points on the 0–100 scale</caption><thead><tr><th>Evidence</th><th>Effect</th></tr></thead><tbody>'+rows+'</tbody></table>':'<p>Contributions: Not recorded.</p>')+
      '<p>Missing contributions are not evidence of zero effect. These are recorded score components, not model thoughts or proof of a good recommendation.</p>';
  }
  return {render, state:()=>null};
}
