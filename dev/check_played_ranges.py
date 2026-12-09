"""Check occurrence coverage with silent synthetic audio in an owned headless browser."""
import argparse
import base64
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from unittest.mock import patch
import wave

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', type=Path, required=True, help='Installed Chromium/Chrome executable')
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright
    import local_audio
    import music
    import intro

    cache = ROOT / 'cache'
    cache.mkdir(exist_ok=True)
    content = io.BytesIO()
    with wave.open(content, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b'\0\0' * 8000)
    src = 'data:audio/wav;base64,' + base64.b64encode(content.getvalue()).decode()
    html = (ROOT / 'player.html').read_text(encoding='utf-8')
    clock = html[html.index('class AudibleTime {'):html.index('let audibleTime=null;')]
    with tempfile.TemporaryDirectory(prefix='coverage-browser-', dir=cache) as profile, sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            profile, executable_path=str(args.browser), headless=True, timeout=30000,
            args=['--mute-audio', '--autoplay-policy=no-user-gesture-required'])
        try:
            page = context.new_page()
            page.add_script_tag(content=clock + '\nwindow.RangeClock=AudibleTime;')
            result = page.evaluate('''async src => {
                const audio=new Audio(src);
                let clock=new RangeClock(audio);
                const deadline=promise=>Promise.race([promise,new Promise((_,reject)=>
                    setTimeout(()=>reject(Error('Fixture playback timed out')),6000))]);
                const event=name=>new Promise(resolve=>audio.addEventListener(name,resolve,{once:true}));
                audio.addEventListener('playing',()=>{clock.running=true;clock.resume()});
                audio.addEventListener('timeupdate',()=>clock.checkpoint());
                audio.addEventListener('pause',()=>{clock.stop();clock.running=false});
                audio.addEventListener('seeking',()=>clock.stop(true));
                audio.addEventListener('seeked',()=>clock.resume());
                let ended=event('ended'); await audio.play(); await deadline(ended);
                const first=clock.played();
                let seeked=event('seeked'); audio.currentTime=0; await deadline(seeked);
                clock=new RangeClock(audio);
                const empty=clock.played();
                await audio.play();
                await deadline(new Promise(resolve=>{
                    const timer=setInterval(()=>{if(audio.currentTime>=.1){clearInterval(timer);resolve()}},10);
                }));
                audio.pause(); clock.stop(); clock.running=false;
                seeked=event('seeked'); audio.currentTime=.8; await deadline(seeked);
                ended=event('ended'); await audio.play(); await deadline(ended);
                const replay=clock.played();
                const lifetime=Array.from({length:audio.played.length},(_,i)=>[audio.played.start(i),audio.played.end(i)]);
                return {duration:audio.duration,first_occurrence:first,replay_before_listening:empty,
                        partial_replay:replay,lifetime_ranges:lifetime};
            }''', src)
            result['browser'] = context.browser.version
        finally:
            context.close()
    assert result['replay_before_listening'] == []
    with tempfile.TemporaryDirectory(prefix='coverage-storage-', dir=cache) as home, patch.object(
        music, 'HERE', home
    ), patch.object(music, 'log'):
        with sqlite3.connect(':memory:') as con:
            local_audio.table(con)
            for key in ('first_occurrence', 'partial_replay', 'lifetime_ranges'):
                exposure = intro.exposure(dict(videoId=key, kind='end', played=result[key]))
                result[key + '_exposure_ms'] = exposure[1] if exposure else None
                path = Path(home, 'cache/audio', key, 'audio.wav')
                path.parent.mkdir(parents=True)
                path.write_bytes(content.getvalue())
                path.with_name('source.json').write_text(json.dumps({'duration':result['duration']}), encoding='utf-8')
                con.execute("insert into local_audio(videoId,state,path,title,artists) values(?,'ready',?,'Fixture','Fixture')",
                            (key, str(path)))
                con.commit()
                local_audio.finish(con, dict(videoId=key, kind='end', dur=result['duration'], played=result[key]))
                result[key + '_retained'] = bool(con.execute('select retained from local_audio where videoId=?', (key,)).fetchone()[0])
    assert result['first_occurrence_retained']
    assert not result['partial_replay_retained']
    full_coverage_ms = sum(end - start for start, end in result['first_occurrence']) * 1000
    assert abs(result['first_occurrence_exposure_ms'] - full_coverage_ms) <= 1, (
        result['first_occurrence'], result['first_occurrence_exposure_ms'], full_coverage_ms)
    start, end = result['partial_replay'][0]
    assert result['partial_replay_exposure_ms'] == round((end - start) * 1000)
    assert result['lifetime_ranges_retained'], 'The native lifetime union reproduces the former false positive'
    (cache / 'm29-native-clock.json').write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result), flush=True)


if __name__ == '__main__':
    main()
