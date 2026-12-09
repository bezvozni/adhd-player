"""Native TikTok library sounds from its web feed, never a keyword proxy.

An available Firefox session is reused in memory. Session presence does not
prove the response is personalized. Original/ambiguous sounds are not admitted.
"""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import ExitStack, contextmanager

import catalog
import music
import source_graph
from . import common

NAME, platform, kind = 'tiktok_foryou', 'tiktok', 'foryou'
LIMIT, MAX_AUDIO_BYTES = 8, 100 * 1024 * 1024
FEED_RETRY_SECONDS = 60
FEED_URL = 'https://www.tiktok.com/foryou'
UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/141.0 Safari/537.36'
_browser_lock = threading.Lock()
VISIBLE_BROWSER_HOLD = '1e309'


def _account_uid_present(scope):
    user = (scope.get('webapp.app-context') or {}).get('user') or {}
    return isinstance(user,dict) and user.get('uid') not in (None,'','0',0)


def _block_browser_request(paused):
    request = paused.get('request') or {}
    mime = next((h['value'].lower() for h in paused.get('responseHeaders') or []
                 if h['name'].lower() == 'content-type'),'')
    path = urllib.parse.urlsplit(request.get('url') or '').path.lower()
    return (paused.get('resourceType') == 'Media' or mime.startswith(('audio/','video/')) or 'mpegurl' in mime
            or request.get('method') not in ('GET','HEAD','OPTIONS')
            or any(x in path for x in ('/api/commit/','/api/stats/','/aweme/v1/aweme/stats/')))


def _chrome_executable():
    for name in ('chrome', 'google-chrome', 'chromium', 'chromium-browser'):
        executable = shutil.which(name)
        if executable:
            return executable
    for directory in (os.environ.get('PROGRAMFILES'), os.environ.get('PROGRAMFILES(X86)'),
                      os.environ.get('LOCALAPPDATA')):
        if directory:
            executable = Path(directory, 'Google', 'Chrome', 'Application', 'chrome.exe')
            if executable.is_file():
                return str(executable)
    return None


@contextmanager
def _headless_browser(deadline):
    """Start and own an isolated Chrome instance with no desktop window."""
    chrome = _chrome_executable()
    if not chrome:
        raise RuntimeError('Chrome or Chromium is required for the TikTok browser feed')

    cache = Path(music.HERE, 'cache').resolve()
    cache.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='tiktok-headless-', dir=cache, ignore_cleanup_errors=True) as folder:
        profile = Path(folder).resolve()
        if not profile.is_relative_to(cache):
            raise RuntimeError('TikTok browser profile is outside music storage')
        process = subprocess.Popen(
            [chrome, '--headless', '--mute-audio', '--no-first-run', '--no-default-browser-check',
             '--remote-debugging-address=127.0.0.1', '--remote-debugging-port=0',
             '--user-data-dir=' + str(profile), 'about:blank'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=music.NO_WINDOW)
        try:
            startup_deadline = min(deadline, time.monotonic() + 6)
            while process.poll() is None and time.monotonic() < startup_deadline:
                try:
                    port, path = (profile / 'DevToolsActivePort').read_text(encoding='utf-8').splitlines()
                    port = int(port)
                except (OSError, ValueError):
                    port, path = 0, ''
                if 0 < port < 65536 and re.fullmatch(r'/devtools/browser/[a-zA-Z0-9-]+', path):
                    yield f'ws://127.0.0.1:{port}{path}'
                    return
                time.sleep(.05)
            raise RuntimeError('TikTok headless browser unavailable')
        finally:
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait(timeout=4)


def release_visible_browser_hold(con):
    """Resume a source paused while the former window-opening worker was running."""
    if con.execute("select 1 from sqlite_master where type='table' and name='feed_state'").fetchone():
        con.execute('delete from feed_state where k=? and v=?', (f'{NAME}:cooldown', VISIBLE_BROWSER_HOLD))


def fetch_browser_feed(timeout=25):
    """Read feed metadata in a private headless browser, without touching the player."""
    if not _browser_lock.acquire(blocking=False):
        raise RuntimeError('TikTok browser feed read already running')
    ws, session = None, None
    resources = ExitStack()
    try:
        import websocket
        deadline = time.monotonic() + max(1,min(25,timeout))
        endpoint = resources.enter_context(_headless_browser(deadline))
        ws = websocket.create_connection(endpoint,timeout=.3,suppress_origin=True,http_no_proxy=['127.0.0.1'])
        serial, responses, body_ids, observed, feeds = 0, {}, {}, {}, []

        def send(method,params=None,scoped=True):
            nonlocal serial
            serial += 1
            message = dict(id=serial,method=method,params=params or {})
            if scoped and session:
                message['sessionId'] = session
            ws.send(json.dumps(message))
            return serial

        def receive():
            message = json.loads(ws.recv())
            if 'id' in message:
                if message['id'] in body_ids:
                    body_ids.pop(message['id'])
                    data = message.get('result') or {}
                    if data.get('base64Encoded'):
                        import base64
                        text = base64.b64decode(data.get('body') or '').decode('utf-8')
                    else:
                        text = data.get('body') or ''
                    try:
                        payload = json.loads(text)
                        if isinstance(payload.get('itemList'),list) and payload['itemList'] and payload.get('statusCode',0) == 0:
                            feeds.append(payload)
                    except (ValueError,TypeError,AttributeError):
                        pass
                else:
                    responses[message['id']] = message
                return
            if message.get('sessionId') != session:
                return
            method, p = message.get('method'), message.get('params') or {}
            if method == 'Fetch.requestPaused':
                if _block_browser_request(p):
                    send('Fetch.failRequest',dict(requestId=p['requestId'],errorReason='BlockedByClient'))
                else:
                    send('Fetch.continueRequest',dict(requestId=p['requestId']))
            elif method == 'Network.responseReceived':
                response = p.get('response') or {}
                url = urllib.parse.urlsplit(response.get('url') or '')
                if (url.hostname in ('www.tiktok.com','tiktok.com') and url.path == '/api/recommend/item_list/'
                        and response.get('status') == 200):
                    observed[p['requestId']] = True
            elif method == 'Network.loadingFinished' and p.get('requestId') in observed:
                body_ids[send('Network.getResponseBody',dict(requestId=p['requestId']))] = True

        def call(method,params=None,scoped=True,cleanup=False):
            ident = send(method,params,scoped)
            until = time.monotonic()+2 if cleanup else min(deadline,time.monotonic()+4)
            while ident not in responses and time.monotonic() < until:
                try:
                    receive()
                except websocket.WebSocketTimeoutException:
                    pass
            response = responses.pop(ident,None)
            if not response or response.get('error'):
                raise RuntimeError('TikTok browser operation unavailable')
            return response.get('result') or {}

        target = call('Target.createTarget',dict(url='about:blank'),False)['targetId']
        session = call('Target.attachToTarget',dict(targetId=target,flatten=True),False)['sessionId']
        call('Page.enable')
        call('Network.enable',dict(maxTotalBufferSize=10_000_000,maxResourceBufferSize=3_000_000))
        call('Fetch.enable',dict(patterns=[dict(urlPattern='*',requestStage='Request'),dict(urlPattern='*',requestStage='Response')]))
        call('Page.addScriptToEvaluateOnNewDocument',dict(source="Object.defineProperty(HTMLMediaElement.prototype,'play',{value:function(){return Promise.resolve()},configurable:true});Object.defineProperty(HTMLMediaElement.prototype,'muted',{get(){return true},set(){},configurable:true});Object.defineProperty(HTMLMediaElement.prototype,'volume',{get(){return 0},set(){},configurable:true});"))
        call('Network.setBlockedURLs',dict(urls=['*.mp4*','*.m4a*','*.mp3*','*.m3u8*','*/aweme/v1/play/*','*/video/tos/*','*/audio/tos/*']))
        import accounts
        cookies = []
        for cookie in accounts.cookies('tiktok.com'):
            domain = cookie.domain.lstrip('.')
            if domain != 'tiktok.com' and not domain.endswith('.tiktok.com'):
                continue
            data = dict(name=cookie.name,value=cookie.value,domain=cookie.domain,path=cookie.path or '/',secure=bool(cookie.secure))
            if cookie.expires and cookie.expires > time.time():
                data['expires'] = cookie.expires
            cookies.append(data)
        if not any(c['name'] in ('sessionid','sessionid_ss','sid_tt') and c['value'] for c in cookies):
            raise RuntimeError('TikTok account session unavailable')
        call('Network.setCookies',dict(cookies=cookies))
        call('Page.navigate',dict(url=FEED_URL))
        while not feeds and time.monotonic() < deadline-2:
            try:
                receive()
            except websocket.WebSocketTimeoutException:
                pass
        state = call('Runtime.evaluate',dict(returnByValue=True,expression="(()=>{let d={};try{d=JSON.parse(document.getElementById('__UNIVERSAL_DATA_FOR_REHYDRATION__')?.textContent||'{}').__DEFAULT_SCOPE__||{}}catch(e){};let u=(d['webapp.app-context']||{}).user||{};return {uid_present:!!(u.uid&&String(u.uid)!=='0'),challenge:!!document.querySelector('[id*=captcha],[class*=captcha]')}})()"))
        state = (state.get('result') or {}).get('value') or {}
        if state.get('challenge'):
            raise RuntimeError('TikTok browser confirmation required')
        if not feeds or not state.get('uid_present'):
            raise RuntimeError('TikTok authenticated feed not verified')
        payload = max(feeds,key=lambda p:len(p['itemList']))
        return dict(payload,feed_mode='account-browser',session_present=True,personalized_verified=True)
    except Exception as e:
        # Never include CDP messages, cookies, signed URLs or account identifiers.
        if isinstance(e,RuntimeError) and str(e).startswith('TikTok '):
            raise
        raise RuntimeError('TikTok browser feed unavailable: ' + type(e).__name__) from None
    finally:
        try:
            if ws:
                # The endpoint belongs to the Chrome process created by _headless_browser.
                try:
                    call('Browser.close',scoped=False,cleanup=True)
                except Exception:
                    pass
                finally:
                    try:
                        ws.close()
                    except OSError:
                        pass
        finally:
            try:
                resources.close()
            finally:
                _browser_lock.release()


def trusted_audio_url(url):
    try:
        u = urllib.parse.urlsplit(url)
        host = (u.hostname or '').lower()
        return bool(u.scheme == 'https' and not u.username and not u.password and u.port in (None, 443)
                    and any(host.endswith('.' + d) or host == d for d in
                            ('tiktokcdn.com', 'tiktokcdn-us.com', 'tiktokcdn-eu.com', 'tiktokv.com')))
    except (ValueError, TypeError):
        return False


def trusted_video_url(url):
    try:
        u = urllib.parse.urlsplit(url)
        return bool(u.scheme == 'https' and u.hostname in ('www.tiktok.com', 'tiktok.com')
                    and not u.username and not u.password and u.port in (None, 443)
                    and re.fullmatch(r'/@[A-Za-z0-9_.]+/video/\d{15,25}/?', u.path))
    except (ValueError, TypeError):
        return False


class _Redirect(urllib.request.HTTPRedirectHandler):
    def __init__(self, audio):
        self.audio = audio

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlsplit(newurl)
        valid = trusted_audio_url(newurl) if self.audio else (parsed.hostname in ('www.tiktok.com', 'tiktok.com')
                and not parsed.username and not parsed.password and parsed.port in (None,443))
        if not valid or urllib.parse.urlsplit(newurl).scheme != 'https':
            raise ValueError('TikTok redirect outside trusted hosts')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _read_page(url, use_account=None):
    if url != FEED_URL and not trusted_video_url(url):
        raise ValueError('unsupported TikTok page URL')
    headers = {'User-Agent': UA, 'Accept': 'text/html', 'Referer': FEED_URL}
    mode = 'public'
    if use_account is not False:
        try:
            import accounts
            cookies = accounts.cookies('tiktok.com')
            session = any(c.name in ('sessionid', 'sessionid_ss', 'sid_tt') and c.value for c in cookies)
            if session:
                headers['Cookie'] = '; '.join(c.name + '=' + c.value for c in cookies)
                mode = 'account-session'
            elif use_account is True:
                raise RuntimeError('TikTok account session unavailable')
        except Exception:
            if use_account is True:
                raise RuntimeError('TikTok account session unavailable') from None
    response = urllib.request.build_opener(_Redirect(False)).open(urllib.request.Request(url, headers=headers), timeout=20)
    with response:
        data = response.read(3_000_001)
    if len(data) > 3_000_000:
        raise ValueError('TikTok page exceeds metadata limit')
    found = re.search(r'<script[^>]+id=[\"\']__UNIVERSAL_DATA_FOR_REHYDRATION__[\"\'][^>]*>(.*?)</script>', data.decode('utf-8'), re.S)
    if not found:
        raise ValueError('TikTok web metadata unavailable')
    scope = json.loads(found.group(1)).get('__DEFAULT_SCOPE__') or {}
    return scope, mode


def fetch_feed(use_account=None):
    scope, mode = _read_page(FEED_URL, use_account)
    feed = scope.get('webapp.foryou.video') or {}
    if not isinstance(feed,dict) or not isinstance(feed.get('itemList'),list) or feed.get('statusCode',0) != 0:
        if mode == 'account-session' and _account_uid_present(scope):
            return fetch_browser_feed()
        raise ValueError('TikTok For You feed unavailable')
    verified = mode == 'account-session' and _account_uid_present(scope) and bool(feed['itemList'])
    return dict(feed, feed_mode=mode, session_present=mode == 'account-session', personalized_verified=verified)


def _native(item, feed_mode):
    sound = item.get('music') or {}
    if sound.get('original') is not False:
        return None, 'original_or_ambiguous'
    mid, title, author = str(sound.get('id') or ''), sound.get('title'), sound.get('authorName')
    url = sound.get('playUrl')
    if not re.fullmatch(r'\d{5,25}', mid) or not isinstance(title, str) or not title.strip() or not isinstance(author, str) or not author.strip():
        return None, 'missing_identity'
    if not trusted_audio_url(url):
        return None, 'untrusted_audio_url'
    try:
        duration = float(sound.get('duration'))
    except (TypeError, ValueError):
        return None, 'invalid_duration'
    if not math.isfinite(duration) or duration <= 0:
        return None, 'invalid_duration'
    user = (item.get('author') or {}).get('uniqueId')
    video = 'https://www.tiktok.com/@' + str(user or '') + '/video/' + str(item.get('id') or '')
    if not trusted_video_url(video):
        return None, 'invalid_video_url'
    slug = re.sub(r'[^\w.-]+', '-', title).strip('-')[:80] or 'sound'
    rec = dict(videoId='tt:' + mid, music_id=mid, title=title.strip(), author=author.strip(), duration=duration,
               play_url=url, source_video_url=video, sound_url='https://www.tiktok.com/music/' + slug + '-' + mid,
               original=False, excerpt=True, feed_mode=feed_mode)
    return rec, None


def tracks_from_feed(payload, limit=LIMIT):
    counts, tracks, seen = {}, [], set()
    if limit <= 0:
        return [], counts
    items = payload.get('itemList') if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return [], {'malformed_feed': 1}
    for item in items[:64]:
        if not isinstance(item, dict):
            counts['malformed_item'] = counts.get('malformed_item', 0) + 1
            continue
        try:
            rec, why = _native(item, payload.get('feed_mode') or 'public')
        except (AttributeError, TypeError, ValueError):
            rec, why = None, 'malformed_item'
        if not rec:
            counts[why] = counts.get(why, 0) + 1
            continue
        if rec['videoId'] in seen:
            counts['duplicate_sound'] = counts.get('duplicate_sound', 0) + 1
            continue
        seen.add(rec['videoId'])
        tracks.append(dict(videoId=rec['videoId'], title=rec['title'], artists=[{'name': rec['author']}],
                           duration_seconds=rec['duration'], tiktok=rec))
        if len(tracks) >= max(0, min(LIMIT, limit)):
            break
    return tracks, counts


def _table(con):
    con.execute('''create table if not exists tiktok_audio(
        videoId text primary key,music_id text,title text,author text,duration real,play_url text,
        source_video_url text,sound_url text,original integer,excerpt integer,feed_mode text,updated real)''')


def _save(con, rec):
    _table(con)
    keys = ('videoId','music_id','title','author','duration','play_url','source_video_url','sound_url','original','excerpt','feed_mode')
    con.execute('insert or replace into tiktok_audio values(?,?,?,?,?,?,?,?,?,?,?,?)',
                tuple(rec[k] for k in keys) + (time.time(),))


def audio_record(con, vid):
    with music._lock:
        _table(con)
        cursor = con.execute('select * from tiktok_audio where videoId=?', (vid,))
        row = cursor.fetchone()
        return dict(zip([c[0] for c in cursor.description], row)) if row else None


def step(con):
    from .feeds import _get, _put
    cooldown = f'{NAME}:cooldown'
    if float(_get(con, cooldown)) > time.time():
        return {'skipped': 'TikTok feed is cooling down'}
    try:
        feed = fetch_feed()
        tracks, reasons = tracks_from_feed(feed)
    except Exception as e:
        _put(con, cooldown, time.time() + FEED_RETRY_SECONDS)
        return {'skipped': 'TikTok feed unavailable: ' + type(e).__name__}
    if not tracks:
        _put(con, cooldown, time.time() + FEED_RETRY_SECONDS)
    result = {'feed_mode': feed.get('feed_mode') or 'public', 'personalized_verified': bool(feed.get('personalized_verified')), 'excluded': reasons}
    mode = result['feed_mode']
    title = ('TikTok · общая лента' if mode == 'public' else 'TikTok · лента аккаунта' if result['personalized_verified']
             else 'TikTok · сессия аккаунта (персонализация не подтверждена)')
    sounds = []
    for item in feed.get('itemList') or []:
        sound = item.get('music') if isinstance(item, dict) else None
        if isinstance(sound, dict) and re.fullmatch(r'\d{5,25}', str(sound.get('id') or '')):
            sounds.append(dict(sound, source_video_id=str(item.get('id') or '')))
    with music._lock:
        feed_id = source_graph.register(con, platform, kind, mode + ':' + FEED_URL, title)
        catalog.capture_page(con, platform, sounds, feed_id)
        con.commit()
    for t in tracks:
        rec = t['tiktok']
        with music._lock:
            _save(con, rec)
            sid = source_graph.register(con, platform, kind, rec['feed_mode'] + ':' + rec['source_video_url'],
                                        'TikTok ' + rec['feed_mode'] + ': ' + rec['title'])
            con.commit()
        result[rec['music_id']] = common.to_pool(con, [t], NAME, 'TikTok library sound excerpt', source_id=sid)
        with music._lock:
            source_graph.link(con,t['videoId'],feed_id)
            con.commit()
    return result


def judge(con, t, detail=''):
    try:
        return _judge(con, t, detail)
    except Exception as e:
        return 'unknown', 'TikTok metadata check ' + type(e).__name__


def _judge(con, t, detail=''):
    """Use a strict metadata reference for existing year/vocal rules, never its audio."""
    rec = audio_record(con, t['videoId'])
    if not rec or rec['original'] or not trusted_audio_url(rec['play_url']):
        return 'unknown', 'TikTok library sound metadata unavailable'
    import local_audio
    import ytsearch
    reference = ytsearch.resolve(rec['author'].split(',')[0].strip(), rec['title'])
    canonical = dict(title=rec['title'], artists=rec['author'], duration_s=rec['duration'])
    if not local_audio._exact_youtube(canonical, reference):
        return 'unknown', 'TikTok release year/vocal status unverified; no exact metadata reference'
    verdict, reason = music.verdict(con, reference, detail)
    fields = ('modern_score','modern_evidence','vocal_score','vocal_evidence','earliest','lyrics_chars')
    with music._lock:
        row = con.execute('select ' + ','.join(fields) + ' from tracks where videoId=?', (reference['videoId'],)).fetchone()
        if row:
            con.execute('insert or ignore into tracks(videoId,title,artists) values(?,?,?)', (t['videoId'],rec['title'],rec['author']))
            con.execute('update tracks set ' + ','.join(k + '=?' for k in fields) + ',verdict=?,reason=?,vtype=?,url=?,yt_twin=? where videoId=?',
                        (*row,verdict,reason,'TIKTOK',rec['sound_url'],reference['videoId'],t['videoId']))
            con.commit()
    return (verdict, reason) if row else ('unknown', 'TikTok reference assessment unavailable')


def _refresh(con, rec):
    scope, _ = _read_page(rec['source_video_url'])
    item = ((scope.get('webapp.video-detail') or {}).get('itemInfo') or {}).get('itemStruct') or {}
    fresh, _ = _native(item, rec['feed_mode'])
    if not fresh or fresh['music_id'] != rec['music_id']:
        raise ValueError('TikTok native sound changed or unavailable')
    with music._lock:
        _save(con, fresh)
        con.commit()
    return fresh


def download_audio(con, track, folder, progress=None):
    """Download the dedicated music object, never the video's mixed soundtrack."""
    rec = audio_record(con, track['videoId'])
    if not rec or rec['original'] or not trusted_audio_url(rec['play_url']):
        raise ValueError('TikTok native audio unavailable')
    if not math.isfinite(float(rec['duration'])) or float(rec['duration']) <= 0:
        raise ValueError('TikTok native duration unavailable')
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'audio.part'
    for attempt in range(2):
        try:
            request = urllib.request.Request(rec['play_url'], headers={'User-Agent': UA, 'Referer': rec['source_video_url']})
            with urllib.request.build_opener(_Redirect(True)).open(request, timeout=15) as response:
                if not trusted_audio_url(response.geturl()):
                    raise ValueError('untrusted TikTok audio response')
                length = int(response.headers.get('Content-Length') or 0)
                if length > MAX_AUDIO_BYTES:
                    raise ValueError('TikTok audio too large')
                total, deadline = 0, time.monotonic() + 60
                with path.open('wb') as output:
                    while True:
                        if time.monotonic() > deadline:
                            raise ValueError('TikTok audio download timeout')
                        data = response.read(65536)
                        if not data:
                            break
                        total += len(data)
                        if total > MAX_AUDIO_BYTES:
                            raise ValueError('TikTok audio too large')
                        output.write(data)
                        if progress:
                            progress(dict(downloaded_bytes=total,total_bytes=length or None,status='downloading'))
                if not total or length and total != length:
                    raise ValueError('TikTok audio truncated')
            break
        except urllib.error.HTTPError as e:
            status = e.code
            e.close()
            if attempt == 0 and status in (401,403,404,410):
                rec = _refresh(con, rec)
                continue
            raise RuntimeError('TikTok audio HTTP ' + str(status)) from None
    probe = Path(music.TOOLS, 'ffmpeg', 'bin', 'ffprobe.exe')
    checked = subprocess.run([str(probe),'-v','error','-show_entries','format=duration,format_name:stream=codec_type',
                              '-of','json',str(path)],capture_output=True,timeout=15,check=True,creationflags=music.NO_WINDOW)
    info = json.loads(checked.stdout)
    measured = float(info['format']['duration'])
    expected = float(rec['duration'])
    if (not math.isfinite(expected) or expected <= 0 or not math.isfinite(measured) or measured <= 0
            or abs(measured-expected) > max(1,expected*.01)
            or not info.get('streams') or any(s.get('codec_type') != 'audio' for s in info['streams'])):
        raise ValueError('TikTok sound is not a complete audio-only excerpt')
    fmt = info['format'].get('format_name') or ''
    ext = '.mp3' if 'mp3' in fmt else '.ogg' if 'ogg' in fmt else '.m4a'
    final = path.with_name('audio' + ext)
    path.replace(final)
    return final, dict(id=rec['music_id'],duration=measured,source_url=rec['sound_url'],
                       source_title=rec['title'],source_author=rec['author'],audio_platform='tiktok',
                       license='not established',excerpt=True,sha256=hashlib.sha256(final.read_bytes()).hexdigest())
