import unittest
from urllib.parse import quote

from backend.download_names import attachment_header, download_filename
from backend.media_api import _attachment_filename


class DownloadNameTests(unittest.TestCase):
    def test_unicode_and_existing_extension(self):
        title = '旅行日记 🎬.MP4'
        filename = download_filename(title, '.mp4')
        self.assertEqual(filename, '旅行日记 🎬.mp4')
        self.assertEqual(attachment_header(filename),
                         'attachment; filename="download.mp4"; filename*=UTF-8\'\'' + quote(filename))

    def test_filename_cannot_escape_directory_or_inject_a_header(self):
        self.assertEqual(download_filename('../片名\\片段:\r\n"纪录"', '.mp4'),
                         '_片名_片段_纪录_.mp4')
        self.assertEqual(download_filename('CON.标题', '.mp4'), '_CON.标题.mp4')
        self.assertEqual(download_filename(' ... ', '.mp4'), '未命名作品.mp4')
        self.assertEqual(download_filename('第 1.2 集', '.mp4'), '第 1.2 集.mp4')
        self.assertEqual(download_filename('题目.exe', '.mp4'), '题目.exe.mp4')

    def test_long_unicode_name_meets_byte_limit(self):
        filename = download_filename('夏🎬' * 200, '.mp4')
        self.assertLessEqual(len(filename.encode()), 240)
        self.assertTrue(filename.endswith('.mp4'))
        self.assertTrue(('夏🎬' * 200).startswith(filename[:-4]))

    def test_media_type_url_and_extractor_fallback(self):
        opaque = 'https://example.org/media?type=.mp4'
        generic = 'application/octet-stream'
        self.assertEqual(_attachment_filename('标题', 'audio/mp4', opaque), '标题.m4a')
        self.assertEqual(_attachment_filename('标题', 'VIDEO/WEBM; ignored=true', opaque, extension_hint='.mp4'), '标题.webm')
        self.assertEqual(_attachment_filename('标题', generic, 'https://example.org/file.WEBP', '.jpg'), '标题.webp')
        self.assertEqual(_attachment_filename('标题', '', opaque, original_url='https://example.org/file.m4a'), '标题.m4a')
        self.assertEqual(_attachment_filename('标题', generic, opaque, extension_hint='.webm'), '标题.webm')
        self.assertEqual(_attachment_filename('标题', generic, opaque, extension_hint='.exe'), '标题.mp4')
