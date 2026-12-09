"""Measure the real timeline during silent synthetic handoffs in owned Chromium."""
import argparse
import io
import json
from pathlib import Path
import re
import tempfile
from urllib.parse import urlparse
import wave

ROOT = Path(__file__).resolve().parents[1]


def silent_audio(duration):
    output = io.BytesIO()
    with wave.open(output, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b'\0\0' * 8000 * duration)
    return output.getvalue()


def check(browser, density, first_duration, next_duration):
    from playwright.sync_api import sync_playwright
    tracks = [dict(queue_id=key, videoId=key, title='Synthetic ' + key, artists='Fixture',
                   platform='youtube', duration_s=duration, bet_score=bet, audio_url='/audio/' + key)
              for key, duration, bet in [('a', first_duration, .7), ('b', next_duration, -.2)]]
    media = {track['videoId']: silent_audio(track['duration_s']) for track in tracks}
    errors, events, held = [], [], []
    loaded = False

    def route_request(route):
        nonlocal loaded
        request = route.request
        parsed = urlparse(request.url)
        if parsed.hostname != '127.0.0.1':
            route.abort()
        elif parsed.path == '/':
            route.fulfill(content_type='text/html', body=(ROOT / 'player.html').read_text(encoding='utf-8'))
        elif parsed.path.startswith('/audio/'):
            content = media[parsed.path.rsplit('/', 1)[-1]]
            headers = {'Accept-Ranges': 'bytes'}
            requested = re.fullmatch(r'bytes=(\d+)-(\d*)', request.headers.get('range', ''))
            if requested:
                start = int(requested[1])
                end = min(int(requested[2]) if requested[2] else len(content)-1, len(content)-1)
                headers['Content-Range'] = f'bytes {start}-{end}/{len(content)}'
                route.fulfill(status=206, headers=headers, content_type='audio/wav', body=content[start:end+1])
            else:
                route.fulfill(headers=headers, content_type='audio/wav', body=content)
        elif parsed.path == '/api/cmd':
            held.append(route)
        else:
            payload = {}
            if parsed.path == '/api/next':
                payload = tracks if not loaded else []
                loaded = True
            elif parsed.path == '/api/event':
                events.append(request.post_data_json)
            elif parsed.path == '/api/feedback':
                payload = []
            elif parsed.path == '/api/stats':
                payload = dict(counts=dict(pool=0, liked=0, disliked=0), sources=[], worker_log=[])
            elif parsed.path == '/api/alive':
                payload = dict(active=None, pages=1)
            route.fulfill(content_type='application/json', body=json.dumps(payload))

    with tempfile.TemporaryDirectory(prefix='timeline-browser-', dir=ROOT / 'cache') as profile, sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(profile, executable_path=str(browser), headless=True,
            viewport=dict(width=1000, height=800), device_scale_factor=density, service_workers='block',
            args=['--mute-audio', '--autoplay-policy=no-user-gesture-required'])
        try:
            context.route('**/*', route_request)
            page = context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto('http://127.0.0.1:18792/', wait_until='domcontentloaded')
            page.wait_for_function('cur?.videoId==="a" && started && X.audio.currentTime>.02')
            page.wait_for_function('X.audio.readyState===4 && !X.audio.seeking')
            page.wait_for_function('B.local.files.get("b")?.readyState===4')
            page.evaluate("""() => {
                selection={single_next:true,selection_trust:70,selection_depth:1,selection_metrics:{}};
                window.readTimeline=()=>{
                    fit();
                    return {duration:X.dur(),position:X.pos(),current:cur.videoId,
                        plot:chartTimeline.right-chartTimeline.left,right:chartTimeline.right,
                        baseline:chartTimeline.baseline,visibleNext:visibleQueue().length,
                        items:chartTimeline.items.map(item=>({key:item.key,phase:item.phase,
                            width:Number(item.n.segment.getAttribute('width')),
                            x:Number(item.n.segment.getAttribute('x')),
                            height:Number(item.n.bar.getAttribute('height'))}))};
                };
                X.audio.pause(); X.seek(0);
            }""")
            page.wait_for_function('!X.audio.seeking')
            first = page.evaluate('readTimeline()')
            assert abs(first['items'][0]['width'] - first['plot']) < .01, first
            page.evaluate('X.seek(X.dur()/2)')
            page.wait_for_function('!X.audio.seeking && Math.abs(X.pos()-X.dur()/2)<.01', timeout=5000)
            middle = page.evaluate('readTimeline()')
            assert abs(middle['items'][0]['width'] - middle['plot']/2) < .1, middle
            assert abs(sum(item['width'] for item in middle['items']) - middle['plot']) < .1, middle
            assert middle['items'][0]['height'] == first['items'][0]['height'], (first, middle)
            page.evaluate("""() => {
                window.handoff=null;
                B.local.files.get('b').addEventListener('playing',()=>{handoff=readTimeline()},{once:true});
                X.seek(X.dur()-.05); X.audio.playbackRate=4; X.audio.play();
            }""")
            page.wait_for_function('cur?.videoId==="b" && handoff!==null')
            handoff = page.evaluate('handoff')
            assert handoff['duration'] == next_duration, handoff
            assert handoff['position'] < .1, handoff
            assert abs(handoff['items'][0]['width'] - handoff['plot']) < 1, handoff
            assert abs(handoff['items'][0]['x'] + handoff['items'][0]['width'] - handoff['right']) < .01, handoff
            assert len(handoff['items']) == 1 and handoff['visibleNext'] == 0, handoff
            page.evaluate('X.audio.pause(); X.seek(X.dur()/2)')
            page.wait_for_function('!X.audio.seeking && Math.abs(X.pos()-X.dur()/2)<.01', timeout=5000)
            alone = page.evaluate('readTimeline()')
            assert alone['items'][0]['width'] > 0 and alone['items'][0]['height'] > 0, alone
            assert not errors, errors
            return dict(density=density, first_seconds=first_duration, next_seconds=next_duration,
                        full_width_at_start=True, filled_at_halfway=True, natural_handoff=True,
                        current_visible_without_future=True, stale_columns=False,
                        handoff_position=handoff['position'], user_windows_controlled=False)
        except Exception as error:
            state = page.evaluate("""({current:cur?.videoId,position:X?.pos(),duration:X?.dur(),
                ready:X?.audio?.readyState,seeking:X?.audio?.seeking,paused:X?.audio?.paused,
                seekable:X?.audio?Array.from({length:X.audio.seekable.length},(_,i)=>
                    [X.audio.seekable.start(i),X.audio.seekable.end(i)]):[],errors:[]})""")
            raise AssertionError(json.dumps(dict(state=state, page_errors=errors))) from error
        finally:
            for route in held:
                try:
                    route.abort()
                except Exception:
                    pass
            context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', type=Path, required=True)
    args = parser.parse_args()
    results = [check(args.browser, density, first, following) for density in (1, 2)
               for first, following in ((100, 12), (12, 100))]
    (ROOT / 'cache/timeline-native.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
    print(json.dumps(results))


if __name__ == '__main__':
    main()
