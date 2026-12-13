"""Native TikTok sound parsing, attribution, trusted download and rule references."""
import io
from collections import deque
from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import urllib.error
import urllib.request

import music
import source_graph
from sources import tiktok as tt
from tests.paths import ROOT


class TikTokTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='tiktok-test-', dir=ROOT/'cache')
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        p = patch.object(music,'DB',str(self.home/'fixture.sqlite'));p.start();self.addCleanup(p.stop)
        self.con = music.db();self.addCleanup(self.con.close)
        self.item = dict(id='1234567890123456789',author={'uniqueId':'artist'},music=dict(
            id='123456789',title='Real Song',authorName='Actual Artist',original=False,duration=12,
            playUrl='https://sf58-ies-music-sg.tiktokcdn.com/music/audio?private=signed-value'))

    def track(self):
        tracks,_ = tt.tracks_from_feed({'itemList':[self.item]})
        with music._lock:
            tt._save(self.con,tracks[0]['tiktok']);self.con.commit()
        return tracks[0]

    def test_library_only_deduplicated_bounded_native_sound_identity(self):
        original=dict(self.item,music=dict(self.item['music'],original=True))
        ambiguous=dict(self.item,music=dict(self.item['music'],original=None))
        tracks,reasons=tt.tracks_from_feed({'itemList':[original,ambiguous,self.item,self.item]})
        self.assertEqual(len(tracks),1)
        self.assertEqual(tracks[0]['videoId'],'tt:123456789')
        self.assertEqual(reasons,{'original_or_ambiguous':2,'duplicate_sound':1})
        self.assertTrue(tracks[0]['tiktok']['excerpt'])
        self.assertEqual(tt.tracks_from_feed({'itemList':[self.item]},limit=0)[0],[])
        many=[dict(self.item,music=dict(self.item['music'],id=str(123456789+i))) for i in range(20)]
        self.assertEqual(len(tt.tracks_from_feed({'itemList':many})[0]),8)

    def test_malformed_feed_and_untrusted_or_invalid_audio_are_not_candidates(self):
        self.assertEqual(tt.tracks_from_feed({})[0],[])
        self.assertEqual(tt.tracks_from_feed({'itemList':[None,{'music':'bad'}]})[0],[])
        for url in ('http://sf.tiktokcdn.com/x','https://127.0.0.1/x','https://sf.tiktokcdn.com.attacker.test/x',
                    'https://secret@sf.tiktokcdn.com/x','https://sf.tiktokcdn.com:444/x'):
            with self.subTest(url=url):
                bad=dict(self.item,music=dict(self.item['music'],playUrl=url))
                self.assertEqual(tt.tracks_from_feed({'itemList':[bad]})[0],[])
        for duration in (None,0,-1,float('nan'),float('inf')):
            bad=dict(self.item,music=dict(self.item['music'],duration=duration))
            self.assertEqual(tt.tracks_from_feed({'itemList':[bad]})[0],[])
        with self.assertRaises(ValueError):
            tt._Redirect(True).redirect_request(None,None,302,'',{},'https://127.0.0.1/private')

    def test_fetch_public_does_not_claim_personalization(self):
        with patch.object(tt,'_read_page',return_value=({'webapp.foryou.video':{'itemList':[self.item]}},'account-session')):
            feed=tt.fetch_feed()
        self.assertTrue(feed['session_present'])
        self.assertFalse(feed['personalized_verified'])

    def test_recognized_account_without_ssr_uses_browser_but_public_failure_does_not(self):
        browser={'itemList':[self.item],'feed_mode':'account-browser','personalized_verified':True}
        scope={'webapp.app-context':{'user':{'uid':'private-id'}}}
        with patch.object(tt,'_read_page',return_value=(scope,'account-session')), \
             patch.object(tt,'fetch_browser_feed',return_value=browser) as fetch:
            self.assertEqual(tt.fetch_feed(),browser)
        fetch.assert_called_once()
        with patch.object(tt,'_read_page',return_value=({},'public')),patch.object(tt,'fetch_browser_feed') as fetch:
            with self.assertRaises(ValueError):tt.fetch_feed(False)
        fetch.assert_not_called()

    def test_browser_read_blocks_media_and_mutations_and_closes_its_own_browser(self):
        class Socket:
            def __init__(sock):sock.incoming=deque();sock.sent=[];sock.closed=False
            def send(sock,text):
                message=json.loads(text);sock.sent.append(message);method=message['method'];result={}
                if method=='Browser.close' and getattr(sock,'disconnect',False):raise OSError('socket closed')
                if method=='Target.createTarget':result={'targetId':'own-tiktok'}
                elif method=='Target.attachToTarget':result={'sessionId':'own-session'}
                elif method=='Network.getResponseBody':result={'body':json.dumps({'itemList':[self.item]})}
                elif method=='Runtime.evaluate':result={'result':{'value':{'uid_present':True,'challenge':False}}}
                sock.incoming.append({'id':message['id'],'result':result})
                if method=='Page.navigate':
                    for name,params in [
                        ('Fetch.requestPaused',{'requestId':'mutating','request':{'method':'POST','url':'https://www.tiktok.com/api/like/'}}),
                        ('Fetch.requestPaused',{'requestId':'media','resourceType':'Media','request':{'method':'GET','url':'https://sf.tiktokcdn.com/audio'}}),
                        ('Network.responseReceived',{'requestId':'feed','response':{'url':'https://www.tiktok.com/api/recommend/item_list/','status':200}}),
                        ('Network.loadingFinished',{'requestId':'feed'})]:
                        sock.incoming.append(dict(method=name,params=params,sessionId='own-session'))
            def recv(sock):return json.dumps(sock.incoming.popleft())
            def close(sock):sock.closed=True
        sock=Socket()
        endpoint='ws://127.0.0.1:50123/devtools/browser/own'
        cookie=SimpleNamespace(name='sessionid',value='private-cookie',domain='.tiktok.com',path='/',secure=True,expires=None)
        with patch.object(tt,'_headless_browser',return_value=nullcontext(endpoint)), \
             patch('websocket.create_connection',return_value=sock) as connect, \
             patch('accounts.cookies',return_value=[cookie]):
            feed=tt.fetch_browser_feed()
        self.assertEqual(connect.call_args.args,(endpoint,))
        self.assertTrue(feed['personalized_verified'])
        self.assertEqual(feed['feed_mode'],'account-browser')
        self.assertTrue(sock.closed)
        failed=[m['params']['requestId'] for m in sock.sent if m['method']=='Fetch.failRequest']
        self.assertEqual(failed,['mutating','media'])
        methods=[m['method'] for m in sock.sent]
        self.assertLess(methods.index('Fetch.enable'),methods.index('Page.navigate'))
        self.assertLess(methods.index('Page.addScriptToEvaluateOnNewDocument'),methods.index('Page.navigate'))
        self.assertEqual(methods[-1],'Browser.close')
        sock=Socket();sock.disconnect=True
        with patch.object(tt,'_headless_browser',return_value=nullcontext(endpoint)), \
             patch('websocket.create_connection',return_value=sock), \
             patch('accounts.cookies',return_value=[cookie]):
            tt.fetch_browser_feed()
        self.assertTrue(sock.closed)
        self.assertTrue(tt._browser_lock.acquire(blocking=False));tt._browser_lock.release()

    def test_browser_failure_is_sanitized_and_releases_overlap_lock(self):
        with patch.object(tt,'_headless_browser',side_effect=RuntimeError('private-cookie-in-upstream-error')):
            with self.assertRaises(RuntimeError) as caught:tt.fetch_browser_feed()
        self.assertNotIn('private-cookie',str(caught.exception))
        self.assertTrue(tt._browser_lock.acquire(blocking=False));tt._browser_lock.release()

    def test_headless_launch_uses_private_profile_and_generated_loopback_endpoint(self):
        from time import monotonic

        process = Mock()
        process.poll.return_value = None
        def launch(args, **kwargs):
            self.assertEqual(args[0], 'fixture-chrome')
            profile = Path(next(arg.split('=', 1)[1] for arg in args if arg.startswith('--user-data-dir=')))
            (profile / 'DevToolsActivePort').write_text('50123\n/devtools/browser/owned', encoding='utf-8')
            self.assertTrue(profile.is_relative_to(self.home.resolve()))
            self.assertIn('--headless', args)
            self.assertIn('--remote-debugging-port=0', args)
            self.assertIn('--remote-debugging-address=127.0.0.1', args)
            self.assertEqual(kwargs['creationflags'], music.NO_WINDOW)
            return process
        with patch.object(music, 'HERE', str(self.home)), patch.object(
            tt, '_chrome_executable', return_value='fixture-chrome'
        ), patch.object(tt.subprocess, 'Popen', side_effect=launch):
            with tt._headless_browser(monotonic()+2) as endpoint:
                self.assertEqual(endpoint,'ws://127.0.0.1:50123/devtools/browser/owned')
        process.wait.assert_called_once_with(timeout=2)
        process.terminate.assert_not_called()

    def test_browser_discovery_uses_path_or_a_standard_windows_installation(self):
        with patch.object(tt.shutil, 'which', return_value='/fixture/chromium'):
            self.assertEqual(tt._chrome_executable(), '/fixture/chromium')
        chrome = self.home / 'Google' / 'Chrome' / 'Application' / 'chrome.exe'
        chrome.parent.mkdir(parents=True)
        chrome.write_bytes(b'fixture')
        with patch.object(tt.shutil, 'which', return_value=None), patch.dict(
            tt.os.environ, {'PROGRAMFILES': str(self.home)}
        ):
            self.assertEqual(tt._chrome_executable(), str(chrome))

    def test_missing_browser_reports_requirement_without_starting_a_process(self):
        from time import monotonic
        with patch.object(tt, '_chrome_executable', return_value=None), patch.object(tt.subprocess, 'Popen') as launch:
            with self.assertRaisesRegex(RuntimeError, 'Chrome or Chromium'):
                with tt._headless_browser(monotonic()+2):
                    self.fail('A missing browser cannot provide an endpoint')
        launch.assert_not_called()

    def test_release_removes_only_legacy_window_hold(self):
        self.con.execute('create table feed_state(k text primary key,v text)')
        key = f'{tt.NAME}:cooldown'
        self.con.executemany('insert into feed_state values(?,?)',
                             [(key, '123'), ('spotify_saved:cooldown', tt.VISIBLE_BROWSER_HOLD)])
        tt.release_visible_browser_hold(self.con)
        self.assertEqual(self.con.execute('select v from feed_state where k=?',(key,)).fetchone()[0], '123')
        self.con.execute('update feed_state set v=? where k=?',(tt.VISIBLE_BROWSER_HOLD,key))
        tt.release_visible_browser_hold(self.con)
        self.assertEqual(self.con.execute('select k from feed_state').fetchall(), [('spotify_saved:cooldown',)])

    def test_empty_tiktok_sample_does_not_immediately_start_another_browser(self):
        with patch.object(tt,'fetch_feed',return_value={'itemList':[], 'feed_mode':'account-browser'}), \
             patch.object(tt.time,'time',return_value=100):
            result = tt.step(self.con)
        self.assertEqual(result['feed_mode'], 'account-browser')
        until = self.con.execute('select v from feed_state where k=?',(f'{tt.NAME}:cooldown',)).fetchone()[0]
        self.assertEqual(float(until), 160)
        with patch.object(tt,'fetch_feed') as fetch, patch.object(tt.time,'time',return_value=120):
            self.assertIn('skipped', tt.step(self.con))
        fetch.assert_not_called()

    def test_step_keeps_native_metadata_and_concrete_video_source_without_secret_logs(self):
        def admit(con,tracks,name,detail,source_id):
            for t in tracks:
                con.execute('insert into tracks(videoId,title,artists) values(?,?,?)',(t['videoId'],t['title'],music.names(t)))
                source_graph.link(con,t['videoId'],source_id)
            con.commit()
            return {'candidates':len(tracks),'passed':0}
        with patch.object(tt,'fetch_feed',return_value={'itemList':[self.item],'feed_mode':'public'}), \
             patch.object(tt.common,'to_pool',side_effect=admit):
            result=tt.step(self.con)
        record=tt.audio_record(self.con,'tt:123456789')
        self.assertEqual(record['music_id'],'123456789')
        self.assertEqual(record['play_url'],self.item['music']['playUrl'])
        sources=source_graph.sources_for(self.con,'tt:123456789')
        self.assertTrue(all((s['platform'],s['kind'])==('tiktok','foryou') for s in sources))
        self.assertTrue(any('/@artist/video/' in s['key'] for s in sources))
        self.assertNotIn('signed-value',json.dumps(result))

    def test_successful_empty_public_feed_registers_truthful_connection_but_failure_does_not(self):
        with patch.object(tt,'fetch_feed',return_value={'itemList':[],'feed_mode':'public'}):
            tt.step(self.con)
        rows=self.con.execute("select key,title from sources where platform='tiktok'").fetchall()
        self.assertEqual(rows,[('public:'+tt.FEED_URL,'TikTok · общая лента')])
        self.con.execute('delete from sources')
        self.con.execute('delete from feed_state where k=?',(f'{tt.NAME}:cooldown',))
        self.con.commit()
        with patch.object(tt,'fetch_feed',side_effect=RuntimeError('private-token')):
            result=tt.step(self.con)
        self.assertNotIn('private-token',json.dumps(result))
        self.assertEqual(self.con.execute('select count(*) from sources').fetchone()[0],0)

    def test_judge_requires_exact_reference_and_never_infers_year_from_native_id(self):
        track=self.track()
        with patch('ytsearch.resolve',return_value=None):
            self.assertEqual(tt.judge(self.con,track)[0],'unknown')
        with patch('ytsearch.resolve',side_effect=RuntimeError('secret-cookie')):
            verdict,reason=tt.judge(self.con,track)
        self.assertEqual(verdict,'unknown');self.assertNotIn('secret-cookie',reason)
        ref=dict(videoId='AbCdEf123_-',title='Real Song',artists=[{'name':'Actual Artist'}],videoType='MUSIC_VIDEO_TYPE_ATV')
        # Equal names without independent duration evidence cannot identify a recording.
        for candidate in (ref, dict(ref, duration='3:00')):
            with patch('ytsearch.resolve', return_value=candidate), patch.object(music, 'verdict') as assess:
                self.assertEqual(tt.judge(self.con, track)[0], 'unknown')
                assess.assert_not_called()
        ref['duration'] = '0:12'
        def assess(con,t,detail):
            con.execute("insert into tracks(videoId,title,artists,modern_score,vocal_score,earliest,lyrics_chars) values(?,?,?,.9,.1,2024,0)",
                        (t['videoId'],t['title'],music.names(t)));con.commit();return 'ok','checked metadata'
        with patch('ytsearch.resolve',return_value=ref),patch.object(music,'verdict',side_effect=assess):
            self.assertEqual(tt.judge(self.con,track),('ok','checked metadata'))
        self.assertEqual(self.con.execute("select earliest,vtype,yt_twin from tracks where videoId='tt:123456789'").fetchone(),
                         (2024,'TIKTOK','AbCdEf123_-'))
        self.assertEqual(tt.audio_record(self.con,track['videoId'])['play_url'],self.item['music']['playUrl'])

    def response(self,data=b'audio-fixture'):
        response=io.BytesIO(data)
        response.headers={'Content-Length':str(len(data))}
        response.geturl=lambda:self.item['music']['playUrl']
        return response

    def probe(self,streams=None,duration='12'):
        return SimpleNamespace(stdout=json.dumps({'format':{'duration':duration,'format_name':'mov,mp4,m4a'},
                                                  'streams':streams or [{'codec_type':'audio'}]}).encode())

    def test_download_is_native_audio_only_excerpt_with_integrity_and_public_attribution(self):
        track=self.track();opener=Mock();opener.open.return_value=self.response()
        with patch.object(tt.urllib.request,'build_opener',return_value=opener), \
             patch.object(tt.subprocess,'run',return_value=self.probe()):
            path,facts=tt.download_audio(self.con,track,self.home/'audio')
        self.assertEqual(path.read_bytes(),b'audio-fixture')
        self.assertEqual((facts['id'],facts['duration'],facts['audio_platform'],facts['excerpt']),('123456789',12,'tiktok',True))
        self.assertNotIn('signed-value',json.dumps(facts))
        request=opener.open.call_args.args[0]
        self.assertEqual(request.full_url,self.item['music']['playUrl'])
        self.assertIsNone(request.get_header('Cookie'))

    def test_expired_audio_refreshes_once_and_limits_bytes_and_mixed_video(self):
        track=self.track();rec=tt.audio_record(self.con,track['videoId'])
        opener=Mock();opener.open.side_effect=[urllib.error.HTTPError('private-url',403,'',{},None),self.response()]
        with patch.object(tt.urllib.request,'build_opener',return_value=opener), \
             patch.object(tt,'_refresh',return_value=rec) as refresh,patch.object(tt.subprocess,'run',return_value=self.probe()):
            tt.download_audio(self.con,track,self.home/'refresh')
        self.assertEqual(opener.open.call_count,2);refresh.assert_called_once()
        for probe in (self.probe(streams=[{'codec_type':'video'},{'codec_type':'audio'}]),self.probe(duration='5')):
            opener=Mock();opener.open.return_value=self.response()
            with patch.object(tt.urllib.request,'build_opener',return_value=opener),patch.object(tt.subprocess,'run',return_value=probe):
                with self.assertRaises(ValueError):tt.download_audio(self.con,track,self.home/'bad')
        response=self.response();response.headers['Content-Length']=str(tt.MAX_AUDIO_BYTES+1);opener.open.return_value=response
        with patch.object(tt.urllib.request,'build_opener',return_value=opener):
            with self.assertRaises(ValueError):tt.download_audio(self.con,track,self.home/'large')


if __name__=='__main__':
    unittest.main()
