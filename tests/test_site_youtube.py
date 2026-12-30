"""Linux-only opt-in flow. All HTTP requests use synthetic local data."""
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.parse import quote

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend import media_api as media, site_youtube as yt
from backend.invite_app import create_app

ORIGIN = 'https://site.example.org'
TITLE = 'A test video 中文 🎬'
KEY = 'TestClip_01'
SOURCE = 'https://youtu.be/' + KEY
WATCH = 'https://www.youtube.com/watch?v=' + KEY
CDN = 'https://example.googlevideo.com/videoplayback?item=fixture'
MESSAGE = 'YouTube: Sign in to confirm you’re not a bot.'
UPSTREAM_ID = 'fixture-job-5678'
PRIVATE = ('googlevideo.com', 'ynvan.com', 'private-spec', 'fixture-sig', 'item=fixture', UPSTREAM_ID, 'tracking=')


def atom(kind, content):
    return (8 + len(content)).to_bytes(4, 'big') + kind + content


def movie(width, height, duration=96):
    track = atom(b'tkhd', bytes(76) + (width << 16).to_bytes(4, 'big') + (height << 16).to_bytes(4, 'big'))
    header = atom(b'mvhd', bytes(12) + (1000).to_bytes(4, 'big') + (duration * 1000).to_bytes(4, 'big'))
    return atom(b'ftyp', b'isomavc1') + atom(b'moov', header + atom(b'trak', track)) + atom(b'mdat', bytes(74000))


class URLTests(unittest.TestCase):
    def test_accept_individual_videos_only(self):
        for url in (SOURCE, WATCH, WATCH + '&t=1#fragment', SOURCE + '/?si=private',
                    'https://m.youtube.com/shorts/' + KEY, 'https://youtube.com/embed/' + KEY):
            self.assertEqual(yt.video_id(url), KEY)
        for url in ('', None, 55, SOURCE + '/part', SOURCE + '?v=unexpected', SOURCE[:-1],
                    WATCH + '&v=', WATCH.replace('.com/', '.com.example/'), WATCH.replace('www.', 'user@www.'),
                    SOURCE.replace('.be/', '.be:443/'), 'https://www.youtube.com/playlist?list=' + KEY,
                    'https://www.youtube.com/channel/' + KEY, 'https://example.org/?url=' + WATCH):
            self.assertEqual(yt.video_id(url), '')

    def test_no_site_routes_or_fallback_in_local_app(self):
        app = FastAPI()
        app.include_router(media.router)
        with patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='0'), TestClient(app) as client, \
                patch.object(media, '_parse_url', side_effect=RuntimeError(MESSAGE)), \
                patch.object(yt, '_public_info') as lookup:
            self.assertEqual(client.get('/api/youtube/preview/invalid').status_code, 404)
            reply = client.post('/api/parse', json={'url': SOURCE, 'youtube_public': True})
            self.assertNotIn('youtube_offer', reply.json())
            lookup.assert_not_called()


class SiteTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='1', XDOWNLOAD_ORIGIN=ORIGIN,
                                     XDOWNLOAD_SPOOL=folder + '/cache', XDOWNLOAD_DATA=folder))
        self.enterContext(patch.object(media, '_cache', {}))
        self.enterContext(patch.object(media, '_download_jobs', {}))
        self.extract = self.enterContext(patch.object(media, '_parse_url', side_effect=RuntimeError(MESSAGE)))
        self.app = create_app()
        self.client = self.enterContext(TestClient(self.app, base_url=ORIGIN, headers={'Origin': ORIGIN}))
        self.calls = []
        self.data = dict(source='youtube', title=TITLE, author={'name': 'Example'}, duration=96,
                         share_url=SOURCE, page_url=WATCH, video_url=CDN,
                         sig={SOURCE: 'fixture-sig', CDN: 'fixture-sig2'}, formats=[
                             dict(width=1920, height=1080, codec='avc1', fps=60, ext='mp4', url='',
                                  format_spec='private-spec', filesize=71000),
                             dict(width=854, height=480, ext='mp4', format_spec='private-spec-2'),
                             dict(width=0, height=0, ext='m4a', format_spec='audio')])
        self.info = dict(type='video', provider_name='YouTube', title=TITLE, author_name='Example',
                         html=f'<iframe src="https://www.youtube.com/embed/{KEY}?feature=oembed"></iframe>')
        self.low = movie(640, 360)
        self.high = movie(1920, 1080)
        self.size = len(self.high)
        self.state = 'done'
        self.invalid_media = False
        self.status = 200
        self.provider_reply = {'code': 200, 'data': self.data}
        self.now = time.monotonic()
        self.enterContext(patch.object(yt, 'time', SimpleNamespace(monotonic=lambda: self.now, sleep=lambda _: None)))
        # Instantiating the site TestClient before patching keeps all requests in-process.
        for kind in ('Client', 'AsyncClient'):
            factory = getattr(httpx, kind)
            self.enterContext(patch.object(httpx, kind, lambda factory=factory, **kw: factory(
                transport=httpx.MockTransport(self.respond), **kw)))
        self.login('alice')

    def login(self, name):
        token = self.app.state.accounts.issue(name)
        r = self.client.post('/api/auth/activate', json=dict(name=name, token=token, password='test-fixture-password'))
        self.assertEqual(r.status_code, 200)

    def respond(self, req):
        self.assertFalse({'cookie', 'authorization', 'referer', 'origin'}.intersection(req.headers.keys()))
        self.calls.append(req.url.path)
        if req.url.host == 'www.youtube.com':
            self.assertEqual(req.url.path, '/oembed')
            self.assertEqual(dict(req.url.params), {'url': SOURCE, 'format': 'json'})
            return httpx.Response(200, json=self.info)
        self.assertEqual(req.url.host, 'ynvan.com')
        headers = {'Set-Cookie': 'upstream=unsent'}
        if req.url.path == '/api/parse':
            self.assertEqual(dict(req.url.params), {'url': SOURCE})
            return httpx.Response(self.status, json=self.provider_reply, headers=headers)
        if req.url.path == '/api/proxy':
            self.assertEqual(dict(req.url.params), {'url': CDN, 'sig': 'fixture-sig2'})
            if self.invalid_media:
                return httpx.Response(302, headers={'Location': 'https://example.org/not-followed'})
            start, end = yt._byte_range(req.headers['range'], len(self.low))
            headers.update({'Content-Type': 'video/mp4', 'Content-Range': f'bytes {start}-{end}/{len(self.low)}',
                            'Content-Disposition': 'attachment; filename="upstream.mp4"'})
            return httpx.Response(206, content=self.low[start:end+1], headers=headers)
        if req.url.path == '/api/download':
            self.assertEqual(req.method, 'POST')
            self.assertEqual(json.loads(req.content), dict(title='video', page_url=SOURCE,
                                                           format_spec='private-spec', sig='fixture-sig'))
            return httpx.Response(202, json={'id': UPSTREAM_ID, 'status': 'queued'}, headers=headers)
        if req.url.path == '/api/jobs/' + UPSTREAM_ID:
            return httpx.Response(200, json=dict(id=UPSTREAM_ID, status=self.state, filesize=self.size), headers=headers)
        if req.url.path == '/api/jobs/' + UPSTREAM_ID + '/file':
            return httpx.Response(200, content=self.high, headers={'Content-Type': 'video/mp4'})
        self.fail('Unexpected upstream request')

    def parse(self, url=WATCH + '&tracking=hidden', **options):
        response = self.client.post('/api/parse', json=dict(url=url, **options))
        for key in PRIVATE:
            self.assertNotIn(key, response.text)
        return response.json()

    def offer(self):
        d = self.parse()
        self.assertTrue(d['can_retry_youtube'])
        self.assertEqual(d['data']['source'], SOURCE)
        self.assertFalse(d['success'])
        return d['youtube_offer']

    def resolve(self, offer=None, **options):
        return self.parse(youtube_public=True, youtube_offer=offer or self.offer(), **options)

    def create_job(self, detail, **options):
        body = {'url': SOURCE, 'format_id': detail['formats'][0]['format_id'], **options}
        return self.client.post('/api/download-jobs', json=body)

    def wait_job(self, response):
        self.assertEqual(response.status_code, 202)
        path = '/api/download-jobs/' + response.json()['job_id']
        for _ in range(100):
            data = self.client.get(path)
            for key in PRIVATE:
                self.assertNotIn(key, data.text)
            if data.json()['status'] in ('ready', 'error'):
                return path, data.json()
            time.sleep(.01)
        self.fail('Download worker did not stop')

    def test_one_confirmation_for_one_work_no_reuse_or_cache(self):
        old = self.offer()
        new = self.offer()
        self.assertNotEqual(old, new)
        for bad in (None, 42, 'invalid', old):
            self.assertEqual(self.parse(youtube_public=True, youtube_offer=bad)['error_code'], 'youtube_offer_expired')
        self.assertEqual(self.resolve(new, url=SOURCE[:-1] + '2')['error_code'], 'youtube_offer_expired')
        self.assertEqual(self.calls, ['/oembed', '/oembed'])
        result = self.resolve(new, url=SOURCE)
        self.assertTrue(result['success'])
        self.assertEqual(result['data']['source'], SOURCE)
        self.assertEqual(self.resolve(new)['error_code'], 'youtube_offer_expired')
        self.assertFalse(media._cache)
        self.assertTrue(self.parse()['can_retry_youtube'])
        self.assertEqual(self.calls, ['/oembed', '/oembed', '/api/parse', '/api/proxy', '/oembed'])

    def test_consent_must_be_boolean_and_offer_expires(self):
        for flag in ('true', 1, [], False):
            token = self.offer()
            self.assertTrue(self.parse(youtube_public=flag, youtube_offer=token)['can_retry_youtube'])
        token = self.offer()
        self.now += 600
        self.assertEqual(self.resolve(token)['error_code'], 'youtube_offer_expired')
        self.assertNotIn('/api/parse', self.calls)

    def test_official_success_or_restriction_never_triggers_provider(self):
        for reason in ('private video', 'members-only', 'age-restricted', 'http error 429',
                       'http error 403', 'copyright', 'drm', 'not available in your country'):
            self.extract.side_effect = RuntimeError(MESSAGE + ' ' + reason)
            self.assertNotIn('youtube_offer', self.parse(url=SOURCE))
        self.extract.side_effect = None
        self.extract.return_value = dict(platform='youtube', source=SOURCE, url='https://example.org/video.mp4')
        self.assertTrue(self.parse(url=SOURCE)['success'])
        self.assertFalse(self.calls)

    def test_missing_public_identity(self):
        self.info['html'] = self.info['html'].replace(KEY,'OtherClip00')
        result = self.parse()
        self.assertNotIn('youtube_offer', result)
        self.assertEqual(result['preview_url'], SOURCE)
        self.assertEqual(self.calls, ['/oembed'])

    def test_unverified_or_mismatched_content_is_rejected(self):
        for changes in (dict(title='wrong'), dict(author=dict(name='Other')), dict(incomplete=True),
                        dict(page_url=WATCH[:-1]+'2'), dict(share_url='https://example.org/')):
            with patch.dict(self.data, changes):
                self.assertEqual(self.resolve()['error_code'], 'youtube_mismatch')
        self.assertNotIn('/api/proxy', self.calls)
        self.assertFalse(self.app.state.youtube.results)

    def test_provider_restriction_consumes_only_the_current_confirmation(self):
        self.provider_reply = dict(code=500, msg='平台暂时限制了服务器的访问，fixture-sig', reason='private-spec')
        token = self.offer()
        reply = self.resolve(token)
        self.assertFalse(reply['success'])
        self.assertEqual(reply['error_code'], 'youtube_provider_restricted')
        self.assertEqual(reply['primary_error_code'], 'youtube_verification')
        self.assertNotIn('youtube_offer', reply)
        self.assertNotIn('url', reply['data'])
        self.assertEqual(self.resolve(token)['error_code'], 'youtube_offer_expired')
        self.assertEqual(self.calls, ['/oembed', '/api/parse'])
        self.assertFalse(self.app.state.youtube.results)
        self.extract.side_effect = RuntimeError('No video formats found')
        fresh = self.parse(refresh=True)
        self.assertEqual(fresh['error_code'], 'youtube_no_formats')
        self.assertNotEqual(token, fresh['youtube_offer'])
        self.assertEqual(self.calls, ['/oembed', '/api/parse', '/oembed'])
        self.assertEqual(self.resolve(fresh['youtube_offer'])['primary_error_code'], 'youtube_no_formats')

    def test_provider_error_categories(self):
        for status, expected in [(401, 'denied'), (403, 'denied'), (429, 'busy'), (500, 'network')]:
            with self.subTest(status=status):
                self.status = status
                self.assertEqual(self.resolve()['error_code'], 'youtube_provider_' + expected)
        self.status = 200
        for code, expected in [(429, 'busy'), ('403', 'denied'), (500, 'empty'), ([], 'empty')]:
            self.provider_reply = dict(code=code, msg='private-spec', reason='fixture-sig')
            self.assertEqual(self.resolve()['error_code'], 'youtube_provider_' + expected)
        self.assertNotIn('/api/proxy', self.calls)

    def test_provider_errors_and_invalid_media(self):
        with patch.dict(self.data, video_url='https://googlevideo.com.example.org/videoplayback'):
            self.assertEqual(self.resolve()['error_code'], 'youtube_provider_empty')
        self.invalid_media = True
        self.assertEqual(self.resolve()['error_code'], 'youtube_provider_network')
        self.invalid_media = False
        for low in (b'invalid', movie(640,360,12)):
            self.low = low
            self.assertEqual(self.resolve()['error_code'], 'youtube_media')
        self.assertFalse(self.app.state.youtube.results)

    def test_formats_filtered_and_no_download_until_requested(self):
        hd = self.data['formats'][0]
        self.data['formats'] += [hd, dict(hd,width=640,height=360), dict(hd,width=720,has_drm=True),
                                 dict(hd,width=960,filesize=yt.MAX_FILE_BYTES+1), dict(hd,width=900,ext='m4a'),
                                 dict(hd,width=1000,format_spec=''), None]
        d = self.resolve()['data']
        self.assertEqual(d['preview_resolution'], 360)
        self.assertEqual([f['height'] for f in d['formats']], [1080,480,360])
        self.assertEqual([f['delivery'] for f in d['formats']], ['site_job','site_job','site_preview'])
        self.assertTrue(all(f['url'] == d['url'] for f in d['formats']))
        self.assertEqual(self.calls, ['/oembed', '/api/parse', '/api/proxy'])
        self.assertEqual(self.create_job(d, url=WATCH).status_code, 403)
        self.assertEqual(self.create_job(d, format_id=d['formats'][0]['format_id']+'9').status_code, 403)
        self.assertFalse(media._download_jobs)

    def test_head_range_download_and_expiry(self):
        d = self.resolve()['data']
        path = d['url']
        n = len(self.low)
        self.assertEqual(self.client.head(path).headers['content-length'], str(n))
        for value in ['bytes=-0', 'bytes=-', 'bytes=4-2', 'bytes=1-2,5-6', 'bytes=%d-' % n]:
            r = self.client.get(path, headers={'Range':value})
            self.assertEqual(r.status_code, 416)
            self.assertEqual(r.headers['content-range'], f'bytes */{n}')
        self.assertEqual(self.calls.count('/api/proxy'), 1)
        for value, start, end in [('bytes=4-9',4,9), ('bytes=-16',n-16,n-1), ('bytes=45-',45,n-1)]:
            r = self.client.get(path, headers={'Range':value})
            self.assertEqual(r.status_code,206)
            self.assertEqual(r.headers['content-range'], f'bytes {start}-{end}/{n}')
            self.assertEqual(r.content,self.low[start:end+1])
            self.assertNotIn('content-disposition', r.headers)
            self.assertNotIn('set-cookie', r.headers)
        r = self.client.get(path+'?download=1')
        self.assertEqual(d['title'], TITLE)
        self.assertIn("filename*=UTF-8''" + quote(TITLE + '.mp4'), r.headers['content-disposition'])
        self.assertEqual(r.content,self.low)
        self.invalid_media = True
        self.assertEqual(self.client.get(path).status_code,502)
        self.now += 900
        self.assertEqual(self.client.head(path).status_code,403)
        self.assertEqual(self.create_job(d).status_code,403)
        self.assertFalse(self.app.state.youtube.results)

    def test_account_isolation(self):
        detail = self.resolve()['data']
        path, job = self.wait_job(self.create_job(detail))
        self.assertEqual(job['status'],'ready')
        offer = self.offer()
        self.client.cookies.clear()
        self.assertEqual(self.client.get(detail['url']).status_code,401)
        self.login('bob')
        self.assertEqual(self.resolve(offer)['error_code'],'youtube_offer_expired')
        self.assertEqual(self.client.get(detail['url']).status_code,403)
        self.assertEqual(self.create_job(detail).status_code,403)
        self.assertEqual(self.client.get(path).status_code,404)
        self.assertEqual(self.client.get(path+'/file').status_code,404)

    def test_hd_job_download_and_cleanup(self):
        detail = self.resolve()['data']
        path, job = self.wait_job(self.create_job(detail, title='Unverified client title'))
        self.assertEqual(job['status'],'ready')
        self.assertEqual(job['total_bytes'],len(self.high))
        self.assertEqual(job['filename'], detail['title'] + '.mp4')
        directory = Path(media._download_jobs[job['job_id']]['directory'])
        response = self.client.get(path + '/file')
        self.assertIn("filename*=UTF-8''" + quote(detail['title'] + '.mp4'), response.headers['content-disposition'])
        self.assertEqual(response.content, self.high)
        self.assertFalse(directory.exists())
        self.assertFalse(media._download_jobs)

    def test_invalid_job_files_are_removed(self):
        d = self.resolve()['data']
        for clip, size, expected in ((self.low,self.size,'download_failed'), (self.high,self.size+1,'download_failed'),
                                     (self.high,yt.MAX_FILE_BYTES+1,'size_limit')):
            self.high, self.size = clip, size
            _, job = self.wait_job(self.create_job(d))
            self.assertEqual(job['status'],'error')
            self.assertEqual(job['error_code'],expected)
            self.assertFalse(Path(media._download_jobs[job['job_id']]['directory']).exists())
