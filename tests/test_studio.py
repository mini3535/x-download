"""Real, generated media only. No user URLs, external services or files are required."""
import io
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import zipfile

from fastapi.testclient import TestClient
from PIL import Image

from backend import media_api, studio
from backend.ffmpeg import ffmpeg_path
from backend.invite_app import create_app, sweep
from backend.materials import artwork, convert, livephoto, wallpaper
from backend.materials.artwork import StudioError

ORIGIN = 'https://xd.example.org'
ROOT = '/api/studio'
REMOTE = 'https://cdn.steamstatic.com/game/loop.gif'
SOURCE = 'https://store.steampowered.com/points/shop/reward/12'


def animation(fmt='GIF'):
    output = io.BytesIO()
    frames = [Image.new('RGBA', (96, 64), color) for color in ('blue', 'orange', 'red', 'white')]
    frames[0].save(output, fmt, append_images=frames[1:], save_all=True, duration=[120, 130, 100, 150], loop=0)
    return output.getvalue()


def _int(*values):
    return struct.pack('<' + 'I' * len(values), *values)


def _string(value):
    return _int(len(value)) + value


def package(files):
    start, records = 0, b''
    for name, data in files:
        records += _string(name.encode()) + _int(start, len(data))
        start += len(data)
    return _string(b'PKGV0001') + _int(len(files)) + records + b''.join(data for _, data in files)


def texture():
    return (b'TEXV0005\0TEXI0001\0' + _int(0, 0, 2, 2, 2, 2, 0) + b'TEXB0001\0' + _int(1, 1, 2, 2, 16)
            + bytes((25, 128, 33, 255)) * 4)


class OfflineTests(unittest.TestCase):
    def test_reject_invalid_parameters(self):
        for key, value in [('speed', 0), ('width', False), ('fps', 25), ('duration', float('inf')),
                           ('start', -1), ('duration', -1), ('duration', 20), ('mode', 'mov')]:
            with self.subTest(key=key), self.assertRaises(StudioError):
                convert.options({'mode': 'gif', key: value})
        with self.assertRaises(StudioError):
            convert.options(dict(mode='apple', duration=4, speed=.5))

    def test_wallpaper_index_and_png_texture(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            source = folder / 'input'
            source.write_bytes(package([('a/test.tex', texture()), ('skip.png', b'not a PNG')]))
            wallpaper.extract(source, folder, '.pkg')
            with zipfile.ZipFile(folder / 'assets.zip') as archive:
                self.assertEqual(archive.namelist(), ['1_test.png'])
                with Image.open(io.BytesIO(archive.read('1_test.png'))) as img:
                    self.assertEqual(img.getpixel((0, 0)), (25, 128, 33, 255))
            self.assertEqual(len(json.loads((folder / 'manifest.json').read_text())['skipped']), 1)
        for bad in ['../picture.png', '/root/picture.png', 'C:\\image.png']:
            with self.assertRaises(ValueError):
                wallpaper.entries(package([(bad, b'')]))
        with self.assertRaises(ValueError):
            wallpaper.entries(package([('x.png', b'hello')])[:-1])

    def test_artwork_hls_variant_ranges_and_restrictions(self):
        url = 'https://a.itunes.apple.com/v/master.m3u8'
        text = '#EXTM3U\n#EXT-X-STREAM-INF:RESOLUTION=500x500,BANDWIDTH=2\nlo.m3u8\n#EXT-X-STREAM-INF:RESOLUTION=1024x1024,BANDWIDTH=4\nhi.m3u8'
        self.assertEqual(artwork.variant(text, url), url.replace('master', 'hi'))
        blocks = ('#EXTM3U\n#EXT-X-MAP:URI="c.mp4",BYTERANGE="30@0"\n#EXTINF:1,\n'
                  '#EXT-X-BYTERANGE:25@30\nc.mp4\n#EXTINF:1,\n#EXT-X-BYTERANGE:25\nc.mp4\n#EXT-X-ENDLIST')
        self.assertEqual([p for _, p in artwork.parts(blocks, url)], [(0, 30), (30, 25), (55, 25)])
        for denied in [blocks.replace('25@30', '25'), blocks.replace('1,', 'nan,'), blocks.replace('#EXT-X-ENDLIST', ''),
                       blocks.replace('#EXT-X-ENDLIST', '#EXT-X-KEY:METHOD=AES-128\n#EXT-X-ENDLIST')]:
            with self.assertRaises(StudioError):
                artwork.parts(denied, url)

    @unittest.skipUnless(ffmpeg_path(), 'FFmpeg required')
    def test_video_and_motion_photo_decoding(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            subprocess.run([ffmpeg_path(), '-v', 'error', '-f', 'lavfi', '-i', 'testsrc2=s=200x110:r=24:d=2',
                            '-vcodec', 'libx264', '-pix_fmt', 'yuv420p', '-threads', '1', '-f', 'mp4', str(folder / 'input')], check=True)
            for mode in ['apple', 'android', 'samsung', 'png', 'gif', 'mp4', 'original', 'pair']:
                with self.subTest(mode=mode):
                    if mode == 'pair':
                        Image.new('RGB', (180, 90), 'navy').save(folder / 'paired', 'JPEG')
                    options = convert.options(dict(mode=mode, start=.1, duration=1, width=160, cover=.35, speed=1.5))
                    result = convert.convert(folder, dict(options, title='去看海'))
                    if mode in ('apple', 'pair'):
                        with zipfile.ZipFile(result) as archive:
                            self.assertEqual(archive.namelist(), ['去看海.JPG', '去看海.MOV'])
                            cover = Path(archive.extract('去看海.JPG', folder))
                            video = Path(archive.extract('去看海.MOV', folder))
                            identifier = livephoto.read_jpeg_identifier(cover)
                            self.assertTrue(identifier and livephoto.mov_has_identifier(video, identifier))
                            result = video
                    elif mode in ('android', 'samsung'):
                        data = result.read_bytes()
                        offset = int(re.search(rb'GCamera:MicroVideoOffset="(\d+)"', data)[1])
                        self.assertEqual(data[-offset + 4:-offset + 8], b'ftyp')
                        result = folder / 'embedded.mp4'
                        result.write_bytes(data[-offset:])
                    elif mode == 'gif':
                        with Image.open(result) as img:
                            self.assertTrue(img.is_animated)
                            self.assertEqual(img.width, 160)
                    subprocess.run([ffmpeg_path(), '-v', 'error', '-i', str(result), '-frames:v', '1', '-f', 'null', '-'], check=True)

    @unittest.skipUnless(ffmpeg_path(), 'FFmpeg required')
    def test_timed_transparent_images(self):
        for fmt in ('GIF', 'PNG', 'WEBP'):
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as temp:
                folder = Path(temp)
                (folder / 'input').write_bytes(animation(fmt))
                result = convert.convert(folder, convert.options({'mode': 'gif', 'square': True}))
                with Image.open(result) as image:
                    self.assertTrue(image.is_animated)
                    self.assertEqual(image.size, (64, 64))


class SiteStudioTests(unittest.TestCase):
    def setUp(self):
        base = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, XDOWNLOAD_DATA=base, XDOWNLOAD_SPOOL=base + '/spool',
                                    XDOWNLOAD_ORIGIN=ORIGIN, XDOWNLOAD_INVITE_MODE='1'))
        self.app = create_app()
        self.store = self.app.state.accounts
        self.studio = self.app.state.studio
        self.c = self.enterContext(TestClient(self.app, base_url=ORIGIN, headers={'Origin': ORIGIN}))
        self.assertEqual(self.c.get(ROOT + '/catalog').status_code, 401)
        self.activate('alice')
        self.uid = self.store.list_members()[0]['id']

    def activate(self, name, daily_limit=5):
        token = self.store.provision(name, daily_limit=daily_limit)
        response = self.c.post('/api/auth/activate', json=dict(name=name, token=token, password='local-test-password'))
        self.assertEqual(response.status_code, 200, response.text)

    def create(self, data, mode='gif', name='去看海.gif'):
        response = self.c.post(ROOT, json=dict(name=name, size=len(data), mode=mode))
        self.assertEqual(response.status_code, 201, response.text)
        return ROOT + '/' + response.json()['job_id']

    def upload(self, url, data, offset=0):
        return self.c.post(url + '/chunk?offset=' + str(offset), content=data, headers={'Content-Type': 'application/octet-stream'})

    def wait(self, url, expected='ready'):
        for _ in range(200):
            data = self.c.get(url).json()
            if data.get('status') in ('ready', 'error'):
                self.assertEqual(data['status'], expected, data)
                return data
            time.sleep(.05)
        self.fail('转换超时')

    def test_catalog_upload_order_isolation_and_expiry(self):
        data = self.c.get(ROOT + '/catalog').json()
        self.assertEqual(len(data['steam']), 2)
        self.assertEqual(len(data['wallpapers']), 5)
        body = b'a' * 70000
        url = self.create(body)
        self.assertEqual(self.c.post(ROOT, content=body).status_code, 413)
        self.assertEqual(self.c.post(url + '/start').status_code, 409)
        self.assertEqual(self.upload(url, body, 10).status_code, 409)
        self.assertEqual(self.upload(url, body[:50000]).json()['offset'], 50000)
        self.assertEqual(self.upload(url, body[50000:], 50000).json()['offset'], 70000)
        self.assertEqual(self.upload(url, b'x', 70000).status_code, 413)
        self.activate('bravo')
        self.assertEqual(self.c.get(url).status_code, 404)
        self.assertEqual(self.c.post(url + '/start').status_code, 404)
        self.assertEqual(self.c.get(url + '/file').status_code, 404)
        self.c.post(url + '/cancel')
        job = next(iter(self.studio.jobs.values()))
        self.assertTrue(job.directory.exists())
        job.updated -= 601
        sweep(self.store, self.studio)
        self.assertFalse(job.directory.exists())
        self.assertFalse(self.studio.jobs)

    def test_wallpaper_zip_and_individual_files_count_once(self):
        self.activate('limited', 1)
        payload = package([('texture.tex', texture()), ('dir/帧.png', animation('PNG'))])
        url = self.create(payload, 'wallpaper', '星空.pkg')
        self.assertEqual(self.upload(url, payload).status_code, 200)
        self.assertEqual(self.c.post(url + '/start').status_code, 202)
        data = self.wait(url)
        self.assertEqual(data['filename'], '星空.zip')
        self.assertEqual(len(data['assets']), 2)
        self.assertEqual(self.c.get(data['assets'][1]['url']).content, animation('PNG'))
        self.assertEqual(self.c.get(url + '/assets/2/file').status_code, 404)
        with zipfile.ZipFile(io.BytesIO(self.c.get(url + '/file').content)) as archive:
            self.assertEqual(archive.namelist(), ['1_texture.png', '2_帧.png'])
        self.assertEqual(self.c.get('/api/me/download-quota').json()['used_today'], 1)
        url2 = self.create(payload, 'wallpaper', 'again.pkg')
        self.upload(url2, payload)
        self.assertEqual(self.c.post(url2 + '/start').status_code, 429)
        self.assertEqual(self.c.get(url2).status_code, 404)
        self.c.post(url + '/cancel')
        self.assertFalse(list(self.studio.spool.iterdir()))

    def test_results_are_private_and_expire_before_sweep(self):
        payload = package([('texture.tex', texture())])
        url = self.create(payload, 'wallpaper', '海洋.pkg')
        self.assertEqual(self.c.get(ROOT + '/results').json()['results'], [])
        self.upload(url, payload)
        self.assertEqual(self.c.post(url + '/start').status_code, 202)
        item = self.wait(url)
        recent = self.c.get(ROOT + '/results').json()['results']
        self.assertEqual([x['filename'] for x in recent], ['海洋.zip'])
        self.assertEqual(recent[0]['download_url'], item['download_url'])
        self.assertNotIn('source', recent[0])
        self.assertNotIn('assets', recent[0])
        job = self.studio.jobs[item['job_id']]
        self.assertTrue(job.directory.exists())
        first = self.c.cookies.jar
        from copy import copy
        cookies = [copy(c) for c in first]
        self.activate('second')
        self.assertEqual(self.c.get(ROOT + '/results').json()['results'], [])
        self.c.cookies.clear()
        for cookie in cookies:
            self.c.cookies.jar.set_cookie(cookie)
        job.updated -= 1201
        self.assertEqual(self.c.get(url + '/file').status_code, 404)
        self.assertFalse(job.directory.exists())
        self.assertEqual(self.c.get(ROOT + '/results').json()['results'], [])

    def test_bad_file_refunded_and_no_paths_saved(self):
        data = b'not a media file'
        url = self.create(data, name='local-filename.gif')
        self.upload(url, data)
        self.c.post(url + '/start')
        self.wait(url, 'error')
        self.assertEqual(self.c.get('/api/me/download-quota').json()['used_today'], 0)
        self.assertNotIn('local-filename', self.c.get('/api/me/downloads').text)
        self.assertFalse(list(self.studio.spool.iterdir()))

    def test_cancel_queued_job_and_refund(self):
        payload = animation()
        url = self.create(payload)
        self.upload(url, payload)
        with patch.object(media_api._download_executor, 'submit') as submit:
            self.c.post(url + '/start')
            self.c.post(url + '/cancel')
            self.assertEqual(self.c.get(url).status_code, 404)
            worker, job = submit.call_args.args
            worker(job)
        self.assertFalse(self.studio.jobs)
        self.assertFalse(list(self.studio.spool.iterdir()))
        self.assertEqual(self.c.get('/api/me/download-quota').json()['used_today'], 0)

    @unittest.skipUnless(ffmpeg_path(), 'FFmpeg required')
    def test_only_own_parser_grant_may_be_converted(self):
        body = dict(mode='gif', url=REMOTE, title='动态头像')
        self.assertEqual(self.c.post(ROOT, json=body).status_code, 403)
        self.app.state.grants.add(self.uid, 'media', REMOTE, source=SOURCE)
        self.assertEqual(self.c.post(ROOT, json=dict(body, mode='pair', paired=REMOTE + '2')).status_code, 403)
        with patch.object(studio, 'fetch_file', side_effect=lambda origin, url, destination, *_: destination.write_bytes(animation())):
            response = self.c.post(ROOT, json=body)
            self.assertEqual(response.status_code, 202, response.text)
            url = ROOT + '/' + response.json()['job_id']
            self.assertEqual(self.wait(url)['filename'], '动态头像.gif')
            self.assertTrue(self.c.get(url + '/file').content.startswith(b'GIF'))
        self.activate('bravo')
        self.assertEqual(self.c.post(ROOT, json=body).status_code, 403)
        self.assertEqual(self.c.get(url + '/file').status_code, 404)
        self.store.enable('alice', False)
        sweep(self.store, self.studio)
        self.assertFalse(list(self.studio.spool.iterdir()))

    def test_upload_limits(self):
        for name, size, mode, status in [('x.exe', 42, 'gif', 400), ('a.png', 0, 'mp4', 413),
                                         ('a.pkg', 129 << 20, 'wallpaper', 413), ('a.mp4', 301 << 20, 'gif', 413)]:
            res = self.c.post(ROOT, json=dict(name=name, mode=mode, size=size))
            self.assertEqual(res.status_code, status)
        self.assertFalse(self.studio.jobs)
