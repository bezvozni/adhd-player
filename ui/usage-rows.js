// UI block: the status rows — the Drive archive, ffmpeg when it needs the listener, Jev and Codex usage in the queue's
// top line, and the player's resources in the diagnostics. They only show what /api/resources and /api/jev-usage return. The page calls refreshResources and
// refreshJevUsage on its timers. See ui/README.md for what a block is.
const JEV_USD_PER_MILLION_INPUT_TOKENS=.042;

export function mount(host, saved){
  const {$, guest:GUEST, preview:PREVIEW}=host;
  const last={resources:saved?.resources, usage:saved?.usage};
  let jevUsagePending=false, resourcesPending=false;
  function renderResources(data){
    last.resources=data;
    const row=$('player-resources');
    row.hidden=!data;
    if(!data) return;
    const percent=value=>Number.isFinite(value)?value.toLocaleString('ru-RU')+'%':'—';
    row.textContent='ЦП '+percent(data.cpu_percent)+' · пик за минуту '+percent(data.cpu_peak)+
      ' · память '+data.ram_mib+' МиБ · пропуски '+data.manual_switches_per_minute+'/мин';
    // Local sound fingerprints are off in the exe (no pyarrow/torch): not shown until they run (issue #136).
    row.title='Сумма по процессам плеера. ЦП в процентах от мощности компьютера. Память по рабочим наборам процессов.';
  }
  // One read at a time: a tick while one is open is skipped, so slow answers do not queue up behind each other (#364).
  async function refreshResources(){
    if(GUEST||PREVIEW||!$('dev').open||resourcesPending) return;
    resourcesPending=true;
    try{ renderResources(await host.api('/api/resources')) }catch{ renderResources(null) }
    finally{ resourcesPending=false }
  }
  function renderCodexUsage(data){
    const row=$('codex-spend');
    row.hidden=!data;
    if(!data) return;
    const number=value=>value.toLocaleString('en-US');
    const windowName=minutes=>minutes===10080?'weekly':minutes===300?'5h':
      minutes==null?'':minutes+' min';
    const windows=data.quota?.windows||[];
    const quota=windows.map(w=>number(w.remaining_percent)+'% '+windowName(w.window_minutes)).join(' / ');
    row.textContent='Codex · '+(quota?quota+' left':'quota unavailable')+' · '+
      number(data.input_tokens+data.output_tokens)+' player tokens';
    row.title='Player requests reported: '+number(data.runs)+' · input: '+number(data.input_tokens)+
      ' · cached input: '+number(data.cached_input_tokens)+' · output: '+number(data.output_tokens)+
      ' · requests with unknown usage: '+number(data.usage_unknown)+
      (data.quota?.credit_balance!=null?' · account credits: '+data.quota.credit_balance:'')+
      windows.filter(w=>w.resets_at).map(w=>' · resets '+new Date(w.resets_at*1000).toLocaleString()).join('');
  }
  function renderJevUsage(data){
    const row=$('jev-spend');
    row.hidden=false;
    const {input_tokens:tokens,last_minute_input_tokens:recent,pending_requests:pending}=data??{};
    if(![tokens,recent,pending].every(value=>Number.isSafeInteger(value)&&value>=0)){
      row.textContent='Jev · usage unavailable';
      row.title='';
      return;
    }
    const dollars=tokens*JEV_USD_PER_MILLION_INPUT_TOKENS/1_000_000;
    const cost=dollars>0&&dollars<.000001?'<$0.000001':'≈$'+dollars.toFixed(6);
    const number=value=>value.toLocaleString('en-US');
    // M07: the cost is our estimate from player tokens, never an account balance; the balance is marked unavailable.
    row.textContent='Jev '+cost+' · '+number(tokens)+' tokens'+(recent?' · '+number(recent)+' last min':'')+' · balance n/a';
    row.title='Player input tokens · last 60 seconds: '+number(recent)+
      ' · estimated at $'+JEV_USD_PER_MILLION_INPUT_TOKENS+' per million input tokens · pending reports: '+number(pending)+
      ' · account balance: unavailable (TypeSafe publishes no balance API; see the typesafe.ai dashboard)';
  }
  function renderDriveTracks(count,archive){
    const row=$('drive-tracks');
    const total=Number.isSafeInteger(archive?.tracks)&&archive.tracks>=0?archive.tracks:count;
    const ok=Number.isSafeInteger(total)&&total>=0;
    row.hidden=!ok;
    if(!ok) return;
    // 2026-12-08: an expired Google login emptied the queue silently. Say so, and renew it with one click.
    if(archive?.auth==='expired'){
      row.dataset.state='expired';
      row.textContent=archive.reconnecting?'Drive · вход: подтверди в браузере…'
        :archive.needs_client?'Drive · для входа нужен файл клиента OAuth':'Drive · вход истёк — войти заново';
      row.title=archive.needs_client&&!archive.reconnecting
        ?'This login was made with a client the player cannot use. Put the Desktop app OAuth client JSON at '+
          'player\\state\\drive\\oauth-client.json (dev/drive-connection.md), then click to sign in.'
        :'Google Drive login expired, so no track can be fetched. Click: the browser opens Google consent; '+
          'the queue refills by itself afterwards.';
      row.onclick=archive.reconnecting?null:()=>{ fetch('/api/drive-login',{method:'POST',body:'{}'}).catch(()=>{}); row.textContent='Drive · вход: подтверди в браузере…' };
      return;
    }
    delete row.dataset.state;
    row.onclick=null;
    const mbps=archive&&Number.isFinite(archive.mbps)&&archive.mbps>=0?archive.mbps:null;
    const tps=archive&&Number.isFinite(archive.tracks_per_second)&&archive.tracks_per_second>=0?archive.tracks_per_second:null;
    const speed=mbps!==null&&tps!==null?' · '+mbps.toFixed(1)+' Mbps · '+tps.toFixed(2)+' tr/s':'';
    const counted='Drive · '+total.toLocaleString('en-US')+(total===1?' track':' tracks');
    // Issue #430: for three weeks no new recording reached Drive and the row went on showing its count. Say so.
    const stalled=archive?.stalled;
    if(stalled&&Number.isSafeInteger(stalled.days)&&stalled.days>=1){
      row.dataset.state='stalled';
      row.textContent=counted+' · новых нет '+stalled.days+' дн.';
      const since=Number.isFinite(stalled.since)?new Date(stalled.since*1000).toLocaleDateString('ru-RU'):'?';
      row.title='No new recording reached Google Drive since '+since+', while recordings wait to be archived'+
        (stalled.error?' · last error: '+stalled.error:'')+'. The picks come only from what is already on Drive.';
      return;
    }
    row.textContent=counted+speed;
    row.title='Verified audio tracks archived on Google Drive'+
      (archive?.window_seconds?' (rolling '+archive.window_seconds+'s upload speed)':'');
  }
  // The exe carries no ffmpeg (ffmpeg_tool.py). While one works nothing is shown. An installation shows that it runs.
  // A system ffmpeg that does not fit keeps being used, and the row asks what to do with it: the listener's own
  // installation is never changed without their answer.
  let ffmpegShown='';
  function renderFfmpeg(tool){
    const row=$('ffmpeg-row');
    if(!row) return;   // a page that is older than this block
    const state=tool?.state;
    const shown=state==='installing'||state==='question'||state==='missing';
    const key=shown?JSON.stringify([state,tool.version,tool.reason,tool.installing,tool.progress,tool.error]):'';
    if(key===ffmpegShown&&row.hidden===!shown) return;   // unchanged: keep the buttons under the pointer
    ffmpegShown=key;
    row.hidden=!shown;
    row.textContent='';
    row.title='';
    delete row.dataset.state;
    if(!shown) return;
    row.dataset.state=state;
    const say=text=>{ const part=document.createElement('span'); part.textContent=text; row.appendChild(part) };
    const offer=(text,action,title)=>{
      const button=document.createElement('button');
      button.type='button'; button.textContent=text; button.title=title;
      button.onclick=()=>{ ffmpegShown=''; row.textContent='ffmpeg · …'; host.api('/api/ffmpeg',{action}).catch(()=>{}) };
      row.appendChild(button);
    };
    const system=()=>offer(state==='missing'?'поставить в систему':'обновить системный','system',
      'Installs the latest stable ffmpeg for this Windows user with winget. Other programs on this PC get it too.');
    const folder=()=>offer('копия в папку плеера','folder',
      'Downloads the latest stable release build (gyan.dev, linked from ffmpeg.org) into the player\'s own folder. '+
      'Nothing else on this PC changes.');
    if(state==='installing'){
      say(tool.installing==='folder'
        ?'ffmpeg · качаю копию в папку плеера…'+(Number.isFinite(tool.progress)?' '+tool.progress+'%':'')
        :'ffmpeg · ставлю последнюю версию…');
      return;
    }
    // The player installs ffmpeg itself only on Windows; elsewhere the listener's own package manager does.
    const can=tool.installable!==false;
    const failed=!can?' Поставь новый своим пакетным менеджером.'
      :tool.error?' Не получилось'+(tool.error==='download_failed'?' скачать':' поставить')+'.':'';
    if(state==='missing'){
      say('ffmpeg не найден, новые треки не скачать.'+failed);
      if(can){ system(); folder() }
      return;
    }
    say({old:'ffmpeg '+tool.version+' устарел (нужен '+tool.needs+'+).',
         no_ffprobe:'рядом с ffmpeg '+tool.version+' нет ffprobe.',
         no_https:'ffmpeg '+tool.version+' собран без https.'}[tool.reason]+failed);
    row.title=tool.path||'';
    if(can){ system(); folder() }
    offer('оставить','keep','Keeps using this ffmpeg and does not ask again until its version changes.');
  }
  async function refreshJevUsage(){
    if(GUEST||PREVIEW||jevUsagePending) return;
    jevUsagePending=true;
    try{ const data=await host.api('/api/jev-usage'); last.usage=data; renderDriveTracks(data?.drive_tracks,data?.drive_archive); renderJevUsage(data); renderCodexUsage(data?.codex); renderFfmpeg(data?.ffmpeg) }
    catch{ renderDriveTracks(null,null); renderJevUsage(null); renderCodexUsage(null) }
    finally{ jevUsagePending=false }
  }
  // After a remount: draw what the previous version last showed, until the next read.
  function render(){
    if(last.resources!==undefined) renderResources(last.resources);
    if(last.usage!==undefined){ renderDriveTracks(last.usage?.drive_tracks,last.usage?.drive_archive); renderJevUsage(last.usage); renderCodexUsage(last.usage?.codex); renderFfmpeg(last.usage?.ffmpeg) }
  }
  function refresh(){ refreshJevUsage(); refreshResources() }
  return {render, refresh, renderResources, refreshResources, renderCodexUsage, renderJevUsage, renderDriveTracks, renderFfmpeg, refreshJevUsage,
    state:()=>({...last})};
}
