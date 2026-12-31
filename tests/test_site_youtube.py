"""Authenticated direct parsing, metadata-only errors and obsolete client requests."""
import os
import tempfile
import unittest
from unittest.mock import patch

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
        self.info = dict(type='video', provider_name='YouTube', title=TITLE, author_name='Example',
                         html=f'<iframe src="https://www.youtube.com/embed/{KEY}?feature=oembed"></iframe>')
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
        self.fail('Unexpected resolver host ' + req.url.host)

    def parse(self, url=SOURCE, **kwargs):
        return self.client.post('/api/parse', json={'url':url, **kwargs})

    def test_verification_is_final_even_with_old_request(self):
        for url in (SOURCE + '?si=tracking', WATCH + '&t=59'):
            result = self.parse(url, youtube_public=True, youtube_offer='old')
            self.assertEqual(result.status_code, 422)
            body = result.json()
            self.assertEqual(body['preview_url'], SOURCE)
            self.assertEqual(body['error_code'], 'youtube_verification')
            self.assertFalse(body['success'])
            self.assertFalse(body.get('can_retry_youtube'))
            self.assertNotIn('youtube_offer', body)
            self.assertNotIn('tracking', result.text)
            self.assertNotIn('bot', result.text)
        self.assertEqual(self.calls, [])
        self.assertFalse(media._cache)

    def test_only_the_official_oembed_can_supply_missing_metadata(self):
        self.extract.side_effect = RuntimeError('no video formats found')
        reply = self.parse(WATCH + '&t=59', youtube_public=True).json()
        self.assertFalse(reply['success'])
        self.assertEqual(reply['data']['title'], TITLE)
        self.assertEqual(reply['data']['source'], SOURCE)
        self.assertEqual(reply['error_code'], 'youtube_no_formats')
        self.assertNotIn('formats', reply['data'])
        self.assertNotIn('youtube_offer', reply)
        self.assertNotIn('html', reply['data'])
        self.assertEqual(self.calls, ['/oembed'])
        self.assertFalse(self.app.state.grants.allows(1, 'media', CDN))

    def test_empty_formats_are_not_cached_or_offered_for_download(self):
        self.extract.side_effect = None
        self.extract.return_value = {'formats': [], 'url': ''}
        self.assertEqual(self.parse().json()['error_code'], 'youtube_no_formats')
        self.assertEqual(self.calls, ['/oembed'])
        self.assertFalse(media._cache)

    def test_wrong_thumbnail_author_html_or_id_cannot_introduce_external_media(self):
        self.extract.side_effect = RuntimeError('no video formats found')
        self.info['thumbnail_url'] = 'https://example.org/not-allowed'
        reply = self.parse().json()
        self.assertEqual(reply['data']['thumbnail'], 'https://i.ytimg.com/vi/' + KEY + '/hqdefault.jpg')
        for change in [{'type':'photo'}, {'provider_name':'Example'}, {'html': self.info['html'].replace(KEY,'Another0000')},
                       {'title': []}, {'title': 'a' * 513}, {'html': '<script></script>'}]:
            with patch.dict(self.info, change):
                self.assertIsNone(self.parse().json()['data'])

    def test_no_further_requests_on_limits_private_or_non_video(self):
        for reason in ['HTTP Error 429', 'HTTP Error 403', 'private video', 'age-restricted', 'members-only',
                       'copyright', 'unavailable', 'confirm your age', 'timed out', 'Premium only']:
            self.extract.side_effect = RuntimeError(reason + ' ?sig=hidden')
            result = self.parse(youtube_public=True)
            self.assertFalse(result.json()['success'])
            self.assertNotIn('hidden', result.text)
            self.assertNotIn('youtube_offer', result.json())
        self.extract.side_effect = RuntimeError('no video formats found')
        self.parse('https://www.youtube.com/playlist?list=sample')
        self.assertEqual(self.calls, [])

    def test_official_metadata_failures_are_sanitized(self):
        self.extract.side_effect = RuntimeError('no video formats found')
        for exc in [TimeoutError('secret'), httpx.ReadTimeout('secret'), ValueError('secret')]:
            with patch.object(yt, '_public_info', side_effect=exc):
                reply = self.parse()
                self.assertEqual(reply.status_code, 422)
                self.assertEqual(reply.json()['preview_url'], SOURCE)
                self.assertIsNone(reply.json()['data'])
                self.assertNotIn('secret', reply.text)

    def test_local_qualities_media_and_format_grants_are_account_bound(self):
        self.extract.side_effect = None
        self.extract.return_value = dict(title=TITLE, source=SOURCE, url=CDN, formats=[
            dict(url=CDN, height=1080, format_id='137', acodec='none', merge_audio=True),
            dict(url=CDN + 'low', height=360, format_id='18')])
        result = self.parse(youtube_public=True, youtube_offer='old').json()
        self.assertTrue(result['success'])
        self.assertEqual([item['height'] for item in result['data']['formats']], [1080, 360])
        self.assertEqual(self.parse().json(), result)
        self.extract.assert_awaited_once()
        self.assertEqual(self.parse(refresh=True).json(), result)
        self.assertEqual(self.extract.await_count, 2)
        self.assertTrue(self.app.state.grants.allows(1, 'media', CDN))
        self.assertTrue(self.app.state.grants.allows(1, 'format:137', SOURCE))
        self.login('bob')
        self.assertEqual(self.client.get('/api/stream', params={'url': CDN}).status_code, 403)
        self.assertEqual(self.client.post('/api/download-jobs', json={'url': SOURCE,'format_id':'137'}).status_code, 403)
        self.assertEqual(self.calls, [])

    def test_legacy_preview_and_external_job_routes_are_retired(self):
        token = 'a' * 32
        self.assertEqual(self.client.get('/api/youtube/preview/' + token).status_code, 404)
        old = {'url': SOURCE, 'format_id':'ytweb-' + token + '-1'}
        self.assertEqual(self.client.post('/api/download-jobs', json=old).status_code, 403)
        self.assertEqual(self.client.get('/api/ytdlp-download', params=old).status_code, 400)
        self.assertFalse(media._download_jobs)
        self.assertEqual(self.calls, [])
