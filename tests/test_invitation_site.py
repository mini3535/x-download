"""Functional checks for the dedicated site. Source and media responses are local fixtures."""
import copy
import re
import os
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi import HTTPException, Request
from fastapi.testclient import TestClient
from backend import media_api as media, live_api as live, cookies, wechat
from backend.accounts import AccountError, Accounts, public_origin, SESSION_TTL
from backend.invite_app import create_app, prepare_spool, sweep, Window
from backend.live_rooms import Variant
from backend.sharing import member, valid_source, MediaGrants

ORIGIN = 'https://video.example.org'
PUBLIC = 'https://www.bilibili.com/video/BV1234'
ROOM = 'https://live.douyin.com/123'
MEDIA = 'https://media.example.org/sample.mp4'
LIVE = 'https://media.example.org/list.m3u8'
DETAIL = {'source': PUBLIC, 'title':'示例', 'url':MEDIA, 'formats':[
    {'format_id':'demo', 'url':MEDIA, 'acodec':'none'}]}
TEST_PASS = 'sample-password-for-local-tests'


class ConfigTests(unittest.TestCase):
    def test_loopback_and_tls(self):
        for origin in ('http://127.0.0.1:18113', ORIGIN):
            with patch.dict(os.environ, XDOWNLOAD_ORIGIN=origin):
                self.assertEqual(public_origin(),origin)
        for origin in ('http://video.example.org','http://0.0.0.0:18113', 'https://video.example.org/path'):
            with patch.dict(os.environ, XDOWNLOAD_ORIGIN=origin), self.assertRaises(ValueError):
                public_origin()

    def test_opt_in(self):
        with patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='0'), self.assertRaises(RuntimeError):
            create_app()
        with patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='1'), self.assertRaises(HTTPException):
            member(Request({'type':'http'}))

    def test_spool_requires_dedicated_directory(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'notes';path.write_text('keep')
            with self.assertRaises(RuntimeError):
                prepare_spool(path.parent)
            self.assertEqual(path.read_text(),'keep')
            prepare_spool(path.parent/'isolated')
            (path.parent/'isolated/jobs/old').write_text('expired')
            prepare_spool(path.parent/'isolated')
            self.assertFalse((path.parent/'isolated/jobs/old').exists())
            self.assertEqual(path.read_text(),'keep')

    def test_budget_replenishes(self):
        budget=Window(2)
        with patch('backend.invite_app.time.monotonic', side_effect=[1,2,3,4,62]):
            self.assertEqual([budget.allow(x) for x in ('a','a','a','b','a')],[True,True,False,True,True])

    def test_grants_expire_by_account(self):
        store = MediaGrants(3)
        store.parsed(1, DETAIL)
        self.assertTrue(store.allows(1,'media',MEDIA))
        self.assertFalse(store.allows(2,'media',MEDIA))
        with patch('backend.sharing.time.monotonic',return_value=time.monotonic()+3601):
            self.assertFalse(store.allows(1,'media',MEDIA))
        self.assertTrue(valid_source(PUBLIC))
        self.assertFalse(valid_source('https://unsupported.example.org/a'))

    def test_one_winner_for_same_invitation(self):
        with tempfile.TemporaryDirectory() as td:
            db=Accounts(Path(td));token=db.issue('member1')
            def activate(_):
                try:return bool(db.authenticate('member1',TEST_PASS,token))
                except AccountError:return False
            with ThreadPoolExecutor(max_workers=2) as pool:
                self.assertEqual(sum(pool.map(activate,[1,2])),1)

    def test_invite_expiry_reissue_and_reset(self):
        with tempfile.TemporaryDirectory() as td:
            db=Accounts(Path(td));token=db.issue('member1',hours=1)
            with patch('backend.accounts.time.time',return_value=time.time()+3601), self.assertRaises(AccountError):
                db.authenticate('member1',TEST_PASS,token)
            new=db.issue('member1')
            with self.assertRaises(AccountError):db.authenticate('member1',TEST_PASS,token)
            session=db.authenticate('member1',TEST_PASS,new)
            self.assertIsNotNone(db.lookup(session))
            with patch('backend.accounts.time.time',return_value=time.time()+SESSION_TTL+1):
                self.assertIsNone(db.lookup(session))
            reset=db.issue('member1',reset=True)
            self.assertIsNone(db.lookup(session))
            self.assertTrue(db.lookup(db.authenticate('member1',TEST_PASS+'2',reset)))
            self.assertEqual(db.path.stat().st_mode & 0o777,0o600)


class SiteTests(unittest.TestCase):
    def setUp(self):
        td=self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ,XDOWNLOAD_DATA=td,XDOWNLOAD_SPOOL=td+'/cache',XDOWNLOAD_ORIGIN=ORIGIN,XDOWNLOAD_INVITE_MODE='1'))
        for module, key in ((media,'_cache'),(media,'_download_jobs'),(live,'_recent_results'),(live,'_recordings')):
            self.enterContext(patch.object(module,key,{}))
        self.app=create_app()
        self.store=self.app.state.accounts
        self.c=self.enterContext(TestClient(self.app,base_url=ORIGIN,headers={'Origin':ORIGIN},follow_redirects=False))

    def activate(self,name='alice'):
        token=self.store.issue(name)
        r=self.c.post('/api/auth/activate',json={'name':name,'token':token,'password':TEST_PASS})
        self.assertEqual(r.status_code,200,r.text)
        return token,r

    def test_login_required_and_ready_probe(self):
        self.assertEqual(self.c.get('/').headers['location'],'/login')
        self.assertEqual(self.c.get('/readyz').status_code, 404)
        self.assertEqual(self.c.get('/readyz', headers={'Host':'127.0.0.1:18113'}).json(), {'ok':True,'mode':'invite'})
        login = self.c.get('/login')
        self.assertRegex(login.headers['x-xd-instance'], r'^[a-f0-9]{32}$')
        other = self.c.get('/login', headers={'Host':'other.example.org'})
        self.assertEqual(other.status_code, 400)
        self.assertEqual(other.headers['x-xd-instance'], login.headers['x-xd-instance'])
        self.assertNotIn('x-xd-instance', self.c.get('/api/me').headers)
        self.assertIn('登录账号',self.c.get('/login').text)
        for path in ['/api/health','/api/me','/api/live/media','/api/stream','/docs','/openapi.json']:
            self.assertEqual(self.c.get(path).status_code,401,path)
        self.assertEqual(self.c.post('/api/parse',json={'url':PUBLIC}).status_code,401)
        self.assertEqual(self.c.post('/api/auth/login',json={},headers={'Origin':'https://other.example'}).status_code,403)
        self.assertEqual(self.c.post('/api/auth/login',json={'name':'x'*33000}).status_code,413)

    def test_login_art_is_public_but_workbench_scripts_require_a_session(self):
        login_assets = ('theme.css', 'coast.svg', 'x-download-mark.svg', 'x-download-logo.svg')
        workbench_assets = ('workbench.css', 'workbench.js', 'platforms.js', 'conductor.svg', 'harbor.svg')
        for name in login_assets:
            response = self.c.get('/assets/' + name)
            self.assertEqual(response.status_code, 200, name)
            self.assertTrue(response.content)
        for name in workbench_assets:
            self.assertEqual(self.c.get('/assets/' + name).status_code, 401, name)
        self.activate()
        for name in workbench_assets:
            response = self.c.get('/assets/' + name)
            self.assertEqual(response.status_code, 200, name)
            self.assertIn('no-store', response.headers['cache-control'])

    def test_shared_homepage_is_personalized_only_after_login(self):
        self.assertEqual(self.c.get('/index.html').headers['location'], '/login')
        self.assertEqual(self.c.get('/assets/players/hls.min.js').status_code, 401)
        self.activate()
        template = (Path(__file__).resolve().parents[1] / 'web/index.html').read_text(encoding='utf-8')
        previous = None
        for path in ('/', '/index.html'):
            response = self.c.get(path)
            nonce = re.search(r"'nonce-([^']+)'", response.headers['content-security-policy'])[1]
            self.assertNotEqual(nonce, previous)
            previous = nonce
            page = response.text.replace(f'<script nonce="{nonce}">', '<script>')
            page, count = re.subn(r'<main data-member-id="[0-9]+" data-account="alice">', '<main>', page)
            self.assertEqual(count, 1)
            self.assertEqual(page, template)

    def test_lifecycle(self):
        token,r=self.activate()
        for part in ('__Host-xd_session=', 'Secure','HttpOnly','SameSite=strict','Path=/'):
            self.assertIn(part,r.headers['set-cookie'])
        self.assertEqual(self.c.get('/api/me').json(),{'name':'alice'})
        self.assertEqual(self.c.post('/api/auth/activate',json={'name':'alice','token':token,'password':TEST_PASS}).status_code,400)
        for path in ['/','/index.html']:
            r=self.c.get(path);self.assertIn('alice',r.text);self.assertNotIn('%%NONCE%%',r.text)
            self.assertIn('no-store',r.headers['cache-control']);self.assertIn('frame-ancestors',r.headers['content-security-policy'])
        self.assertEqual(self.c.get('/docs').status_code,404)
        self.assertEqual(self.c.post('/api/auth/logout').status_code,200)
        self.assertEqual(self.c.get('/api/me').status_code,401)
        self.assertEqual(self.c.post('/api/auth/login',json={'name':'alice','password':TEST_PASS}).status_code,200)
        self.store.enable('alice',False)
        self.assertEqual(self.c.get('/api/me').status_code,401)
        self.store.enable('alice',True)
        self.assertEqual(self.c.get('/api/me').status_code,401)

    def test_parser_grants_and_cookies(self):
        self.activate()
        with patch.object(media,'_parse_url',return_value=DETAIL) as parse:
            for i in range(2):self.assertTrue(self.c.post('/api/parse',json={'url':PUBLIC}).json()['success'])
            self.assertEqual(parse.call_count,1)
            with patch.object(media,'_proxy_stream',return_value=media.Response(b'demo',media_type='video/mp4')):
                self.assertEqual(self.c.get('/api/stream',params={'url':MEDIA}).content,b'demo')
            self.activate('bob')
            self.assertEqual(self.c.get('/api/stream',params={'url':MEDIA}).status_code,403)
            self.assertTrue(self.c.post('/api/parse',json={'url':PUBLIC}).json()['success'])
            self.assertEqual(parse.call_count,2)
        self.assertFalse(any(cookies.load_cookies().values()))
        self.assertEqual(cookies.cookie_header_for_url(PUBLIC),'')
        self.assertIsNone(cookies.ytdlp_cookiefile())
        health=self.c.get('/api/health').json();self.assertTrue(health['ok']);self.assertFalse(health['douyin_cookie'])

    def test_oversized_parse_is_returned_with_grants_but_not_retained(self):
        self.activate()
        data = {**DETAIL, 'desc': '图' * (media._SITE_CACHE_ENTRY_BYTES // 3 + 1)}
        with patch.object(media, '_parse_url', return_value=data) as parse:
            for _ in range(2):
                response = self.c.post('/api/parse', json={'url': PUBLIC})
                self.assertEqual(response.json()['data'], data)
            self.assertEqual(parse.call_count, 2)
            self.assertFalse(media._cache)
            self.assertTrue(self.app.state.grants.allows(1, 'media', MEDIA))

    def test_wechat_consent_and_cached_grants_are_scoped_to_the_account(self):
        self.activate()
        short = 'https://weixin.qq.com/sph/PublicExample'
        link = 'https://finder.video.qq.com/sample.mp4'
        with (patch.dict(os.environ, XDOWNLOAD_WECHAT_PUBLIC='0', XDOWNLOAD_WECHAT_ASK='1'),
              patch.object(wechat, '_official_feed', return_value={'feedInfo': {'description': '作品'}}),
              patch.object(wechat, '_public_feed', return_value={'video_url': link}) as public,
              patch.object(wechat, '_probe_format', return_value={'url': link, 'vcodec': 'h264'})):
            self.assertEqual(self.c.get('/api/health').json()['wechat_mode'], 'ask')
            start = self.c.post('/api/parse', json={'url': short})
            self.assertTrue(start.json()['can_retry_public'])
            self.assertFalse(self.app.state.grants.allows(1, 'media', link))
            public.assert_not_called()
            result = self.c.post('/api/parse', json={'url': short + '?tracking=private', 'wechat_public': True})
            self.assertEqual(result.json()['data']['url'], link)
            self.assertTrue(self.app.state.grants.allows(1, 'media', link))
            self.activate('bob')
            self.assertEqual(self.c.get('/api/stream', params={'url': link}).status_code, 403)
            self.assertTrue(self.c.post('/api/parse', json={'url': short}).json()['can_retry_public'])
            public.assert_awaited_once_with(short)

    def test_site_reports_safe_parse_categories(self):
        self.activate()
        for reason, expected in [('Sign in to confirm', '登录'), ('HTTP Error 429', '频率'),
                                 ('HTTP Error 403', '拒绝'), ('站点仅允许访问公网媒体地址。', 'DNS'),
                                 ('timed out', 'x diagnose'), ('Fresh cookies are needed', '登录')]:
            with patch.object(media, '_parse_url', side_effect=RuntimeError(reason + ' ?token=hidden')):
                result = self.c.post('/api/parse', json={'url': PUBLIC}).json()
                self.assertIn(expected, result['error'])
                self.assertNotIn('hidden', result['error'])

    def test_jobs_are_private_and_limited(self):
        self.activate()
        self.app.state.grants.parsed(1,DETAIL)
        path='/api/download-jobs';body={'url':PUBLIC,'format_id':'demo'}
        with patch.object(media._download_executor,'submit'):
            response=self.c.post(path,json=body)
            self.assertEqual(response.status_code,202,response.text)
            uid=response.json()['job_id'];job=media._download_jobs[uid]
            self.assertEqual(Path(job['directory']).parent,self.app.state.job_dir/'1')
            self.assertEqual(self.c.post(path,json=body).status_code,429)
        output=Path(job['directory'])/'test.mp4';output.write_bytes(b'0123456789')
        job.update(output=str(output),status='ready')
        url=path+'/'+uid
        self.assertEqual(self.c.get(url+'/file',headers={'Range':'bytes=0-3'}).content,b'0123')
        self.activate('bob');self.assertEqual(self.c.get(url).status_code,404)
        self.assertEqual(self.c.get(url+'/file').status_code,404)
        self.assertEqual(self.c.post(path,json=body).status_code,403)
        self.assertTrue(output.is_file());job['updated_at']=time.time()-3610
        sweep(self.store);self.assertFalse(output.exists())

    def test_live_access_and_cleanup(self):
        self.activate()
        body={'url':ROOM};path='/api/live/recordings'
        with patch.object(live,'_validate_remote_url'),patch.object(live,'_room_details',return_value={'variants':[Variant('hd1','hls',LIVE)]}):
            d=self.c.post('/api/live/parse',json=body).json()['data']
        params={'url':d['source'],'result_id':d['result_id'],'stream_name':d['formats'][0]['stream_name']}
        with patch.object(live._record_executor,'submit'):
            r=self.c.post(path,json=params);self.assertEqual(r.status_code,202,r.text)
            uid=r.json()['data']['job_id']
            self.assertEqual(self.c.post(path,json=params).status_code,429)
        job=live._recordings[uid];record=Path(job['path']);self.assertEqual(record.parent,self.app.state.recording_dir/'1')
        record.parent.mkdir();record.write_bytes(b'12345')
        url=path+'/'+uid
        segment='https://media.example.org/s.ts'
        with patch.object(live,'_fetch_manifest',return_value=live._rewrite_manifest('#EXTM3U\ns.ts\n',LIVE,{})):
            self.assertEqual(self.c.get('/api/live/manifest',params={'url':LIVE}).status_code,200)
            self.assertTrue(self.app.state.grants.allows(1,'live',segment))
        self.activate('bob')
        self.assertEqual(self.c.post(path,json=params).status_code,409)
        self.assertEqual(self.c.get(url).status_code,404)
        self.assertEqual(self.c.post(url+'/stop').status_code,404)
        self.assertFalse(job['stop_event'].is_set())
        self.assertEqual(self.c.get('/api/live/manifest',params={'url':LIVE}).status_code,403)
        self.assertEqual(self.c.get('/api/live/media',params={'url':segment}).status_code,403)
        self.store.enable('alice',False);sweep(self.store);self.assertTrue(job['stop_event'].is_set())
        job.update(status='finished',bytes_written=5,updated_at=time.time()-43201)
        self.assertEqual(self.c.get(url+'/file').status_code,404)
        sweep(self.store);self.assertFalse(record.exists())

    def test_only_supported_sources(self):
        self.activate()
        with patch.object(media,'_parse_url') as parse:
            for path in ['parse','info','ytdlp','tkinfo','download']:
                self.assertEqual(self.c.post('/api/'+path,json={'url':'https://unsupported.example.org/a'}).status_code,400)
            parse.assert_not_called()
        for path in ['/api/gallery-download','/api/ytdlp-download']:
            self.assertEqual(self.c.get(path,params={'source':PUBLIC,'url':PUBLIC,'format_id':'hd'}).status_code,403)


    def test_media_file_completion_and_partial_transfer(self):
        self.activate()
        self.app.state.grants.parsed(1,DETAIL)
        def make_file(source,fmt,merge,folder,progress=None):
            file=folder/'test.mp4';file.write_bytes(b'0123456789');return file
        with patch.object(media,'_download_selected_file',side_effect=make_file):
            job=self.c.post('/api/download-jobs',json={'url':PUBLIC,'format_id':'demo'}).json()
            endpoint='/api/download-jobs/'+job['job_id']
            for _ in range(60):
                state=self.c.get(endpoint).json()
                if state['status']=='ready':break
                time.sleep(.01)
            self.assertEqual(state['status'],'ready')
            part=self.c.get(state['download_url'],headers={'Range':'bytes=3-5'})
            self.assertEqual((part.status_code,part.content),(206,b'345'))
            self.assertEqual(self.c.get(state['download_url']).content,b'0123456789')
            self.assertEqual(self.c.get(endpoint).status_code,404)

    def test_recording_reads_fixture_and_returns_only_to_creator(self):
        from io import BytesIO
        from unittest.mock import MagicMock
        self.activate()
        sample=b'FLV'+bytes(85)
        src='https://media.example.org/data.flv'
        with patch.object(live,'_validate_remote_url'),patch.object(live,'_room_details',return_value={'variants':[Variant('hd1','flv',src)]}):
            d=self.c.post('/api/live/parse',json={'url':ROOM}).json()['data']
        plan={'url':d['source'],'result_id':d['result_id'],'stream_name':d['formats'][0]['stream_name']}
        stream=MagicMock();stream.open.return_value=BytesIO(sample)
        with patch.object(live,'_new_streamlink_session'),patch.object(live,'_record_stream',return_value=stream):
            job=self.c.post('/api/live/recordings',json=plan).json()['data']
            endpoint='/api/live/recordings/'+job['job_id']
            for _ in range(60):
                state=self.c.get(endpoint).json()['data']
                if state['status']=='finished':break
                time.sleep(.01)
            self.assertEqual(state['status'],'finished',state)
            self.assertEqual(state['bytes_written'],len(sample))
            self.assertEqual(self.c.get(state['download_url']).content,sample)
            self.assertEqual(self.c.get(endpoint).status_code,404)

    def test_budget_rejects_new_tasks_on_low_disk(self):
        from types import SimpleNamespace
        self.activate()
        with patch('backend.invite_app.shutil.disk_usage',return_value=SimpleNamespace(free=12345)):
            for url in ['/api/download-jobs','/api/live/recordings']:
                self.assertEqual(self.c.post(url,json={}).status_code,507)

    def test_short_lived_auth_is_excluded_from_url_and_body(self):
        token,response=self.activate()
        self.assertEqual(response.json(), {'success':True})
        self.assertNotIn(token,self.c.get('/').text)
        self.assertNotIn(token,self.store.path.read_bytes().decode('latin-1'))
        self.assertNotIn(TEST_PASS,self.store.path.read_bytes().decode('latin-1'))
        self.assertEqual(self.c.get('/api/me').headers['referrer-policy'],'no-referrer')
