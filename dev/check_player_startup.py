"""Check the real player with synthetic silent media in owned headless Chromium profiles."""
import argparse
import io
import json
from pathlib import Path
import tempfile
from urllib.parse import urlparse
import wave


ROOT = Path(__file__).resolve().parents[1]


def check(browser, html_path, blocked):
    from playwright.sync_api import Error, sync_playwright

    content = io.BytesIO()
    with wave.open(content, 'wb') as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b'\0\0' * 8000 * 15)
    html = html_path.read_text(encoding='utf-8').replace(
        '</body>', '<img hidden src="/pending-cover" alt="Synthetic delayed resource"></body>')
    events, ratings, errors, held = [], [], [], []
    tracks = [dict(queue_id=i, videoId='startup-fixture-'+str(i), title='Fixture '+str(i),
                   artists='Synthetic', platform='youtube', duration_s=15,
                   audio_url='/audio/fixture.wav?id='+str(i)) for i in (1, 2)]

    def route_request(route):
        request = route.request
        parsed = urlparse(request.url)
        if parsed.hostname != '127.0.0.1':
            route.abort()
            return
        path = parsed.path
        if path == '/':
            route.fulfill(status=200, content_type='text/html', body=html)
        elif path == '/audio/fixture.wav':
            route.fulfill(status=200, content_type='audio/wav', body=content.getvalue())
        elif path in ('/api/cmd', '/pending-cover'):
            held.append(route)  # Keep load pending without blocking DOMContentLoaded or audio.
        else:
            payload = {}
            if path == '/api/next':
                if any(event['kind'] == 'start' for event in events):
                    held.append(route)  # Model/refill latency must not block the prepared successor.
                    return
                payload = tracks
            elif path == '/api/event':
                events.append(request.post_data_json)
            elif path == '/api/stats':
                payload = dict(counts=dict(pool=0, liked=0, disliked=0), sources=[], worker_log=[])
            elif path == '/api/feedback':
                payload = []
            elif path == '/api/rate':
                ratings.append(request.post_data_json)
            elif path == '/api/alive':
                payload = dict(active=None, pages=1)
            elif path == '/api/jev-usage':
                payload = dict(input_tokens=0, last_minute_input_tokens=0, pending_requests=0)
            elif path == '/api/codex-usage':
                payload = dict(runs=0, input_tokens=0, cached_input_tokens=0, output_tokens=0, usage_unknown=0)
            route.fulfill(status=200, content_type='application/json', body=json.dumps(payload))

    cache = ROOT / 'cache'
    cache.mkdir(exist_ok=True)
    flags = ['--mute-audio']
    if blocked:
        flags += ['--disable-features=PreloadMediaEngagementData,MediaEngagementBypassAutoplayPolicies']
    else:
        flags += ['--autoplay-policy=no-user-gesture-required']
    with tempfile.TemporaryDirectory(prefix='startup-browser-', dir=cache) as profile, sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(
            profile, executable_path=str(browser), headless=True, args=flags,
            ignore_default_args=['--autoplay-policy=no-user-gesture-required'] if blocked else [],
            service_workers='block', timeout=30000)
        try:
            page = context.new_page()
            page.set_default_timeout(8000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            context.route('**/*', route_request)
            page.add_init_script("window.fixtureLoadFired=false; addEventListener('load',()=>window.fixtureLoadFired=true)")
            page.goto('http://127.0.0.1:18791/', wait_until='domcontentloaded', timeout=10000)
            if blocked:
                page.wait_for_function("!document.getElementById('startbtn').hidden")
                assert page.locator('#status').inner_text() == 'Your browser needs permission to play audio'
                assert not events and not ratings, (events, ratings)
                page.evaluate('window.fixtureAudio=X.audio; window.fixtureTrack=cur')
                assert page.evaluate('document.activeElement.id') == 'startbtn'
                # Only the owned headless page receives this synthetic activation.
                page.keyboard.press('Enter')
            page.wait_for_function('started && X.audio.currentTime > .05 && !X.audio.paused')
            page.wait_for_function("document.getElementById('startbtn').hidden")
            assert not page.evaluate('window.fixtureLoadFired'), 'The pending image must not delay first playback'
            if blocked:
                assert page.evaluate('X.audio===window.fixtureAudio && cur===window.fixtureTrack')
            page.wait_for_timeout(100)
            assert [(event['kind'], event['videoId']) for event in events] == [('start', tracks[0]['videoId'])], events
            assert not ratings, ratings
            assert not errors, errors
            gap = None
            if not blocked:
                page.wait_for_function("B.local.files.get('startup-fixture-2')?.readyState===4")
                page.evaluate("""() => {
                    window.fixtureNext=B.local.files.get('startup-fixture-2'); window.handoff={};
                    X.audio.addEventListener('ended',()=>handoff.end=performance.now(),{once:true});
                    fixtureNext.addEventListener('playing',()=>handoff.play=performance.now(),{once:true});
                }""")
                page.wait_for_function('cur.queue_id===2 && started && X.audio.currentTime>.05', timeout=20000)
                assert page.evaluate('X.audio===window.fixtureNext')
                assert not page.evaluate('window.fixtureLoadFired')
                page.wait_for_timeout(100)
                assert [event['kind'] for event in events] == ['start', 'end', 'start'], events
                gap = page.evaluate('handoff.play-handoff.end')
                assert isinstance(gap, (int, float)) and 0 <= gap < 1000, gap
            return dict(blocked_initially=blocked, browser=context.browser.version,
                        played_before_window_load=True,
                        start_events=sum(event['kind'] == 'start' for event in events), ratings=len(ratings),
                        same_track_after_permission=True if blocked else None,
                        natural_handoff_ms=gap, refill_delayed=True, user_windows_controlled=False)
        except Exception as error:
            state = page.evaluate("""({ready:document.readyState,load:window.fixtureLoadFired,
                current:cur?.videoId,started,status:document.getElementById('status').textContent,
                audio:X?.audio?{ready:X.audio.readyState,paused:X.audio.paused,
                    position:X.audio.currentTime,error:X.audio.error?.code}:null})""")
            raise AssertionError(json.dumps(dict(blocked=blocked, state=state, errors=errors, events=events))) from error
        finally:
            for route in held:
                try:
                    route.abort()
                except Error:
                    pass  # A closed context or completed request needs no further cleanup.
            context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', type=Path, required=True)
    parser.add_argument('--html', type=Path, default=ROOT / 'player.html')
    args = parser.parse_args()
    results = [check(args.browser, args.html, blocked) for blocked in (False, True)]
    (ROOT / 'cache/startup-native.json').write_text(json.dumps(results, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(results), flush=True)


if __name__ == '__main__':
    main()
