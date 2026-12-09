"""Check column bounds and artwork pixels in isolated, silent Chromium pages."""
import argparse
import json
from pathlib import Path
import struct
import tempfile
from urllib.parse import urlparse
import zlib

from check_timeline import silent_audio

ROOT = Path(__file__).resolve().parents[1]


def fixture_png():
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 48, 32, 8, 2, 0, 0, 0)) +
            chunk(b'IDAT', zlib.compress((b'\0' + bytes((120, 160, 180)) * 48) * 32)) + chunk(b'IEND', b''))


def check(browser, density, viewport):
    from playwright.sync_api import sync_playwright
    image, audio = fixture_png(), silent_audio(100)
    errors = []

    def route_request(route):
        parsed = urlparse(route.request.url)
        if parsed.hostname == 'i.ytimg.com':
            route.fulfill(content_type='image/png', body=image)
        elif parsed.hostname != '127.0.0.1':
            route.abort()
        elif parsed.path == '/':
            route.fulfill(content_type='text/html', body=(ROOT / 'player.html').read_text(encoding='utf-8'))
        elif parsed.path == '/audio/synthetic':
            route.fulfill(content_type='audio/wav', body=audio)
        else:
            payload = dict(counts=dict(pool=0, liked=0, disliked=0), sources=[], worker_log=[])
            route.fulfill(content_type='application/json', body=json.dumps(payload))

    with tempfile.TemporaryDirectory(prefix='column-browser-', dir=ROOT / 'cache') as profile, sync_playwright() as pw:
        context = pw.chromium.launch_persistent_context(profile, executable_path=str(browser), headless=True,
            viewport=viewport, device_scale_factor=density, service_workers='block',
            args=['--mute-audio', '--autoplay-policy=no-user-gesture-required'])
        try:
            context.route('**/*', route_request)
            page = context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto('http://127.0.0.1:18793/?preview', wait_until='domcontentloaded')
            page.evaluate("""async () => {
                ++playVersion; clearTimeout(retry); clearTimeout(gate); retry=null;
                window.fixtureAudio=new Audio('/audio/synthetic'); await fixtureAudio.play();
                window.fixturePosition=0;
                X={audio:fixtureAudio,pos:()=>fixturePosition,dur:()=>100,
                    play(){throw Error('Rendering cannot play')},pause(){throw Error('Rendering cannot pause')}};
                cur={queue_id:'column-current',videoId:'column-current',title:'Long title '.repeat(30),
                    artists:'Long artist '.repeat(20),platform:'youtube',bet_score:.9,
                    bet_contributions:{experience:.02,session_mood:.4,jev:.1},
                    artwork_urls:[1,2,3].map(i=>'https://i.ytimg.com/fixture-'+i+'.png')};
                q=[{queue_id:'column-next',videoId:'column-next',title:'Next '.repeat(40),
                    artists:'Fixture',platform:'spotify',bet_score:-.9,duration_s:12}];
                selection={single_next:true,selection_trust:70,selection_depth:1,selection_metrics:{}};
                showTrack(); fit();
                window.columnGeometry=()=>{
                    fit();
                    const row=document.getElementById('track-current'), item=chartTimeline.items[0];
                    const height=Number(item.n.bar.getAttribute('height'));
                    return {hidden:row.hidden,top:parseFloat(row.style.top),height:parseFloat(row.style.height),
                        barTop:chartTimeline.baseline-height,barHeight:height,
                        reasons:document.getElementById('track-current-reasons').textContent,
                        calculatedReasons:choiceReasons(cur),current:cur.videoId,
                        contributionKeys:Object.keys(cur.bet_contributions||{}),
                        scrollbar:[row,...row.querySelectorAll('*')].some(element=>{
                            const style=getComputedStyle(element);
                            return ['auto','scroll'].includes(style.overflowX)||['auto','scroll'].includes(style.overflowY);
                        }),
                        images:[...row.querySelectorAll('img')].filter(image=>image.complete&&image.naturalWidth).map(image=>{
                            const rect=image.getBoundingClientRect();
                            return {width:rect.width*devicePixelRatio,height:rect.height*devicePixelRatio,
                                naturalWidth:image.naturalWidth,naturalHeight:image.naturalHeight,
                                maxWidth:image.style.maxInlineSize,maxHeight:image.style.maxBlockSize};
                        }),sameAudio:X.audio===fixtureAudio,paused:fixtureAudio.paused};
                };
            }""")
            page.wait_for_function('fixtureAudio.currentTime>.02')
            before = page.evaluate('fixtureAudio.currentTime')
            page.wait_for_function("[...document.querySelectorAll('#track-current-artwork img')].every(i=>i.complete&&i.naturalWidth&&i.style.maxInlineSize)")
            measurements = []
            for position in (0, 40, 80, 92, 99):
                page.evaluate('(position)=>{fixturePosition=position;fit()}', position)
                page.wait_for_function("[...document.querySelectorAll('#track-current-artwork img')].every(i=>i.complete&&i.naturalWidth&&i.style.maxInlineSize)")
                facts = page.evaluate('columnGeometry()')
                assert facts['sameAudio'] and not facts['paused'], facts
                assert not facts['scrollbar'], facts
                assert facts['reasons'].startswith('Current session mood ↑'), facts
                if position == 99:
                    assert facts['hidden'], facts
                if not facts['hidden']:
                    assert facts['top'] >= facts['barTop'] - .01, facts
                    assert facts['height'] <= facts['barHeight'] + .01, facts
                for image_facts in facts['images']:
                    assert image_facts['width'] <= image_facts['naturalWidth'] + .01, image_facts
                    assert image_facts['height'] <= image_facts['naturalHeight'] + .01, image_facts
                measurements.append(dict(position=position, hidden=facts['hidden'], images=len(facts['images'])))
            page.evaluate('fixturePosition=0; cur.bet_score=-.9; q[0].bet_score=.9')
            assert page.evaluate('columnGeometry().hidden'), 'Low bet must not pin metadata outside its height'
            page.wait_for_timeout(200)
            assert page.evaluate('fixtureAudio.currentTime') > before + .1
            assert not errors, errors
            return dict(density=density, viewport=viewport, cases=measurements,
                        low_bet_bounded=True, no_scrollbars=True, strongest_recorded_factor_first=True,
                        source_pixel_cap=True, same_audio_advancing=True, user_windows_controlled=False)
        finally:
            context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--browser', type=Path, required=True)
    args = parser.parse_args()
    results = [check(args.browser, density, viewport) for density in (1, 2)
               for viewport in (dict(width=1000, height=800), dict(width=480, height=360))]
    (ROOT / 'cache/column-native.json').write_text(json.dumps(results, indent=2), encoding='utf-8')
    print(json.dumps(results))


if __name__ == '__main__':
    main()
