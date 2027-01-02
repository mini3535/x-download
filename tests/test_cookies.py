from __future__ import annotations

import unittest
import http.cookiejar
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from backend.cookies import save_x_cookies
from backend import media_api as media


class BrowserCookieInputTests(unittest.TestCase):
    def test_tiktok_plain_cookie_and_existing_jar_both_reach_the_parser(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'cookies.txt'
            original = '''# Netscape HTTP Cookie File
.youtube.com	TRUE	/	TRUE	0	SID	youtube-value
'''
            path.write_text(original)
            seen = []
            def factory(options):
                jar = http.cookiejar.MozillaCookieJar(options['cookiefile'])
                jar.load(ignore_discard=True, ignore_expires=True)
                seen.extend((cookie.domain, cookie.name, cookie.value) for cookie in jar)
                return fake.return_value
            with (patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='0'),
                  patch.object(media, 'load_cookies', return_value={'tiktok_cookie': 'sessionid=tiktok-value'}),
                  patch.object(media, 'ytdlp_cookiefile', return_value=str(path)),
                  patch.object(media.engines.yt_dlp.load(), 'YoutubeDL') as fake):
                fake.side_effect = factory
                fake.return_value.__enter__.return_value.extract_info.return_value = {'url': 'https://example.org/sample.mp4'}
                media._ytdlp_extract('https://www.tiktok.com/@sample/video/123456789')
                temporary = Path(fake.call_args.args[0]['cookiefile'])
            self.assertIn(('.youtube.com', 'SID', 'youtube-value'), seen)
            self.assertIn(('.tiktok.com', 'sessionid', 'tiktok-value'), seen)
            self.assertEqual(path.read_text(), original)
            self.assertFalse(temporary.exists())

    def test_shared_mode_never_loads_a_local_cookie_file(self):
        with (patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='1'),
              patch.object(media, 'ytdlp_cookiefile') as configured,
              patch.object(media, 'load_cookies') as values):
            with media._extractor_cookiefile('https://www.tiktok.com/@sample/video/123456789') as cookiefile:
                self.assertIsNone(cookiefile)
            configured.assert_not_called()
            values.assert_not_called()

    def test_temporary_platform_cookie_file_is_removed_after_failure(self):
        with (patch.dict(os.environ, XDOWNLOAD_INVITE_MODE='0'),
              patch.object(media, 'ytdlp_cookiefile', return_value=None),
              patch.object(media, 'load_cookies', return_value={'douyin_cookie': 'Cookie: sessionid=example'})):
            with self.assertRaisesRegex(RuntimeError, 'example failure'):
                with media._extractor_cookiefile('https://www.douyin.com/video/123456789') as cookiefile:
                    temporary = Path(cookiefile)
                    self.assertTrue(temporary.exists())
                    raise RuntimeError('example failure')
            self.assertFalse(temporary.exists())

    def test_merges_x_json_into_netscape_file(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cookies.txt"
            path.write_text(
                "# Netscape HTTP Cookie File\n"
                ".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tyoutube-secret\n"
                ".x.com\tTRUE\t/\tTRUE\t0\told\told-value\n",
                encoding="utf-8",
            )
            exported = """[
              {"domain":".x.com","expirationDate":1900000000,"httpOnly":true,
               "name":"auth_token","path":"/","secure":true,"value":"new-token"},
              {"domain":".example.com","name":"ignored","value":"private"}
            ]"""
            self.assertEqual(save_x_cookies(exported, path), 1)
            content = path.read_text(encoding="utf-8")
            self.assertIn(".youtube.com\tTRUE\t/\tTRUE\t0\tSID\tyoutube-secret", content)
            self.assertIn("#HttpOnly_.x.com\tTRUE\t/\tTRUE\t1900000000\tauth_token\tnew-token", content)
            self.assertNotIn("old-value", content)
            self.assertNotIn("private", content)

    def test_accepts_plain_x_cookie_header(self) -> None:
        with TemporaryDirectory() as directory:
            path = Path(directory) / "cookies.txt"
            self.assertEqual(save_x_cookies("auth_token=token; ct0=csrf", path), 2)
            content = path.read_text(encoding="utf-8")
            self.assertIn("\tauth_token\ttoken", content)
            self.assertIn("\tct0\tcsrf", content)


if __name__ == "__main__":
    unittest.main()
